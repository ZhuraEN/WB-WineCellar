"""Python-логика обязана принимать те же решения, что и эталонный JS-контроллер.

python tests/test_parity.py [файл.jsonl] - без аргумента прогоняет сохранённые трейсы.
"""
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar.control import CellarController, Inputs  # noqa: E402

DEFAULT_TRACES = [Path(__file__).parent / "trace_random.jsonl.gz", Path(__file__).parent / "trace_scenario.jsonl.gz"]


def compare(lines) -> tuple:
    ctl = CellarController()
    cells = {}
    n = bad = 0
    first = None
    for line in lines:
        rec = json.loads(line)
        s = rec["s"]
        res = ctl.step(Inputs(
            system_enabled=s["enabled"], target_temp=s["targetTemp"], temp_hyst=s["tempHyst"],
            target_hum=s["targetHum"], hum_hyst=s["humHyst"],
            **{k: v for k, v in rec["i"].items()}), rec["t"])
        cells.update(res.cells)
        o = res.outputs
        got = {"compressor": o.compressor, "heater": o.heater, "exhaust": o.exhaust, "crankcase": o.crankcase,
               "nozzles": o.nozzles, "valve": o.valve, "fan_relay": o.fan_relay, "fan_speed": o.fan_speed}
        diffs = {k: (rec["o"][k], got[k]) for k in got if got[k] != rec["o"][k]}
        # До первой записи ячейка хранит значение по умолчанию из описания устройства, сравниваем только записанные.
        for k, v in rec["c"].items():
            if k in cells and cells[k] != v:
                diffs["cell:" + k] = (v, cells[k])
        if res.buzzer.enabled != rec["b"]["enabled"] and not res.buzzer.pulse_ms:
            diffs["buzzer"] = (rec["b"]["enabled"], res.buzzer.enabled)
        if bool(res.buzzer.pulse_ms) != rec["b"]["pulse"]:
            diffs["pulse"] = (rec["b"]["pulse"], res.buzzer.pulse_ms)
        n += 1
        if diffs:
            bad += 1
            if first is None:
                first = (n, rec["i"], s, diffs)
    return n, bad, first


def main() -> int:
    paths = [Path(p) for p in sys.argv[1:]] or DEFAULT_TRACES
    rc = 0
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as f:
            n, bad, first = compare(f)
        print(f"{path.name}: циклов {n}, расхождений {bad}")
        if first:
            print("первое:", first)
        if bad or not n:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
