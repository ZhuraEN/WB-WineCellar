"""Этап 2: логика без вспомогательных устройств - обратки, притока, нагревателя, форсунок, скорости вентилятора."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, web  # noqa: E402
from wine_cellar import devices as roles  # noqa: E402
from tests.example import MAPPING as EXAMPLE  # noqa: E402
from wine_cellar import service as sv  # noqa: E402
from tests.test_sensors import no_crankcase  # noqa: E402
from tests.test_service import Base, T0  # noqa: E402

STEP = control.CONTROL_INTERVAL_S * 1000
NO_INTAKE = dict(intake_installed=False, intake_temp=None, intake_hum=None, intake_dew=None)
NO_SUPPLY = dict(supply_installed=False, supply_temp=None, supply_hum=None, supply_dew=None)


def run(ctl, seconds, start=3_600_000, **over):
    res, now = None, start
    while now - start <= seconds * 1000:
        res = ctl.step(no_crankcase(**over), now)
        now += STEP
    return res


class WithoutIntakeAndSupply(unittest.TestCase):
    def test_no_sensor_fault_and_cooling_runs(self):
        res = run(control.CellarController(), control.SENSOR_FAULT_SEC + 60, room_temp=13.0, **NO_INTAKE, **NO_SUPPLY)
        self.assertFalse(res.cells["SensorFault"])
        self.assertTrue(res.cells["CoolingActive"])
        self.assertTrue(res.cells["OutdoorUnit"])
        for cell in ("IntakeTemp", "SupplyTemp", "IntakeDewPoint", "SupplyHum"):
            self.assertNotIn(cell, res.cells)

    def test_installed_but_silent_is_a_fault(self):
        res = run(control.CellarController(), control.SENSOR_FAULT_SEC + 60, intake_temp=None, intake_dew=None)
        self.assertTrue(res.cells["SensorFault"])

    def test_room_dew_replaces_intake_dew_for_purge(self):
        """Осушение без обратки: испаритель сравнивается с точкой росы погреба, продувка всё равно наступает."""
        ctl = control.CellarController()
        wet = dict(room_hum=80.0, room_dew=9.0, evap_temp=2.0, **NO_INTAKE, **NO_SUPPLY)
        res = run(ctl, control.COMPRESSOR_STARTUP_DELAY_SEC + control.DEHUM_PURGE_TRIGGER_MIN * 60 + 30, **wet)
        self.assertTrue(res.cells["Dehumidifying"])
        self.assertTrue(res.cells["PurgeActive"])

    def test_no_reheat_without_supply(self):
        wet = dict(room_hum=80.0, evap_temp=3.0, **NO_SUPPLY)
        res = run(control.CellarController(), 120, **wet)
        self.assertTrue(res.cells["Dehumidifying"])
        self.assertFalse(res.outputs.heater)


class WithoutHeaterOrNozzles(unittest.TestCase):
    def test_cold_room_without_heater_waits(self):
        res = run(control.CellarController(), 60, room_temp=10.0, intake_temp=10.0, heater_installed=False)
        self.assertFalse(res.cells["HeatingActive"])
        self.assertFalse(res.outputs.heater)
        self.assertFalse(res.outputs.fan_relay)
        self.assertIn("ОЖИДАНИЕ", res.cells["Status"])

    def test_cold_room_with_heater_heats(self):
        res = run(control.CellarController(), 60, room_temp=10.0, intake_temp=10.0)
        self.assertTrue(res.outputs.heater)

    def test_dry_room_without_nozzles_does_not_humidify(self):
        res = run(control.CellarController(), 60, room_hum=60.0, nozzles_installed=False)
        self.assertFalse(res.cells["Humidifying"])
        self.assertFalse(res.outputs.nozzles)

    def test_dehum_reheat_needs_heater(self):
        wet = dict(room_hum=80.0, evap_temp=3.0, supply_temp=5.0, heater_installed=False)
        res = run(control.CellarController(), 120, **wet)
        self.assertTrue(res.cells["Dehumidifying"])
        self.assertFalse(res.outputs.heater)


class Roles(unittest.TestCase):
    def test_minimal_set_is_enough(self):
        minimal = {k: (EXAMPLE[k] if k in roles.REQUIRED_KEYS else "") for k in roles.BY_KEY}
        self.assertEqual(roles.clean(minimal)["supply_temp"], "")
        self.assertEqual(set(roles.REQUIRED_KEYS), {"room_temp", "room_hum", "evap_temp", "compressor", "valve", "fan_relay"})

    def test_intake_needs_humidity_or_dew(self):
        with self.assertRaisesRegex(ValueError, "Для обратки"):
            roles.clean({**EXAMPLE, "intake_hum": "", "intake_dew": ""})
        self.assertTrue(roles.clean({**EXAMPLE, "intake_hum": ""}))


class Service(Base):
    def minimal(self, c):
        c.apply_devices({k: (EXAMPLE[k] if k in roles.REQUIRED_KEYS else "") for k in roles.BY_KEY})

    def test_flags_follow_assignments(self):
        c = self.controller()
        i = c.inputs()
        self.assertTrue(i.intake_installed and i.supply_installed and i.heater_installed and i.nozzles_installed)
        self.minimal(c)
        i = c.inputs()
        self.assertFalse(i.intake_installed or i.supply_installed or i.heater_installed or i.nozzles_installed)
        self.assertIsNotNone(i.room_dew)  # точка росы погреба считается, если её датчика нет

    def test_minimal_installation_runs(self):
        c = self.controller()
        self.minimal(c)
        res = c.tick(T0)
        self.assertNotIn("НЕ НАСТРОЕНО", res.cells["Status"])
        self.assertFalse([w for w, _ in self.relay_writes() if "wb-mao4_9" in w])

    def test_removed_sensor_cells_are_cleared(self):
        c = self.controller()
        self.minimal(c)
        c.publish_meta()
        for cell in ("IntakeTemp", "SupplyHum", "CondenserTemp"):
            self.assertIn((sv.topic(sv.DEVICE, cell), "", True), self.bus.sent)
        self.assertNotIn((sv.topic(sv.DEVICE, "RoomTemp"), "", True), self.bus.sent)


class Page(unittest.TestCase):
    def test_state_tells_what_is_installed(self):
        import tempfile, os  # noqa: E401
        from tests.test_web import FakeLive
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            settings = web.SettingsStore(os.path.join(d, "settings.json"))
            settings.save_devices({**EXAMPLE, "heater": "", "supply_temp": ""})
            app = web.App(FakeLive(), history_db=os.path.join(d, "none.db"), settings=settings,
                          links=web.LinkStore(os.path.join(d, "links.json")))
            for state in (app.state(), app.viewer_state()):
                self.assertFalse(state["installed"]["heater"])
                self.assertFalse(state["installed"]["supply_temp"])
                self.assertTrue(state["installed"]["valve"])


if __name__ == "__main__":
    unittest.main()
