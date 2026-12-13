// Прогоняет эталонный JS-контроллер и пишет его решения построчно в JSON Lines:
//   node make_trace.js random <циклов> <seed> > trace.jsonl
//   node make_trace.js history <hist.csv.gz> <дней> > trace.jsonl
// Каждая строка: {"t": мс, "i": входы, "o": выходы, "c": ячейки, "b": зуммер}.
const fs = require('fs'), vm = require('vm'), zlib = require('zlib'), path = require('path');
const CTRL = 'WineCellar_Baseline_Controller';
const CELLS = ['Status','RoomTemp','RoomHum','EvapTemp','SupplyTemp','IntakeTemp','CrankcaseTemp','RoomCO2','RoomVOC','Fan010','CoolingActive','HeatingActive','Humidifying','Dehumidifying','IdleActive','PurgeActive','FreezeProtect','LeakDetected','RefrigerantFault','NoCoolingFault','SensorFault','OutdoorUnit','ValveRelay','HeaterRelay','NozzlesRelay','FanRelay','Crankcase','ExhaustRelay'];
const NUMERIC_KEYS = { room_temp: ['wb-msw-v4_50', 'Temperature'], room_hum: ['wb-msw-v4_50', 'Humidity'], room_dew: ['wb-msw-v4_50', 'Dew Point'], room_co2: ['wb-msw-v4_50', 'CO2'], room_voc: ['wb-msw-v4_50', 'Air Quality (VOC)'], evap_temp: ['wb-mai6_2', 'IN 3 Temperature'], crankcase_temp: ['wb-mai6_2', 'IN 1 P Temperature'], supply_temp: ['HTE.Vx-RS485_1', 'air_temperature'], supply_hum: ['HTE.Vx-RS485_1', 'relative_humidity'], supply_dew: ['HTE.Vx-RS485_1', 'dew_point_temperature'], intake_temp: ['HTE.Vx-RS485_2', 'air_temperature'], intake_hum: ['HTE.Vx-RS485_2', 'relative_humidity'], intake_dew: ['HTE.Vx-RS485_2', 'dew_point_temperature'], leak_input: ['wb-gpio', 'W1_IN'] };

const devs = { 'wb-mr6cu_13': { K1: false, K2: false, K3: false, K4: false }, 'wb-mr3_230': { K1: false, K2: false, K3: false }, 'wb-mao4_9': { 'Channel 1 Dimming Level': 0 }, buzzer: { enabled: false } };
for (const k in NUMERIC_KEYS) { const [d] = NUMERIC_KEYS[k]; devs[d] = devs[d] || {}; }
let tick = null, nowMs = 1800000000000, pulses = 0;
class FakeDate extends Date { constructor(...a) { super(...(a.length ? a : [nowMs])); } }
const sb = { dev: devs, Date: FakeDate, log: () => {}, setTimeout: f => { pulses++; f(); }, setInterval: f => { tick = f; }, parseFloat, isNaN, Math, String,
  defineVirtualDevice: (id, d) => { devs[id] = {}; for (const k in d.cells) devs[id][k] = d.cells[k].value; } };
vm.createContext(sb);
vm.runInContext(fs.readFileSync(path.join(__dirname, 'reference', 'controller_reference.js'), 'utf8'), sb);

function step(input, settings) {
  for (const k in NUMERIC_KEYS) { const [d, c] = NUMERIC_KEYS[k]; if (input[k] === null || input[k] === undefined) delete devs[d][c]; else devs[d][c] = input[k]; }
  const ctl = devs[CTRL]; ctl.SystemEnabled = settings.enabled; ctl.TargetTemp = settings.targetTemp; ctl.TempHysteresis = settings.tempHyst; ctl.TargetHum = settings.targetHum; ctl.HumHysteresis = settings.humHyst;
  nowMs += 5000; pulses = 0; devs.buzzer = { enabled: false }; tick();
  const a = devs['wb-mr3_230'], b = devs['wb-mr6cu_13'], c = {};
  for (const n of CELLS) c[n] = ctl[n];
  return JSON.stringify({ t: nowMs, s: settings, i: input,
    o: { compressor: a.K1, heater: a.K2, exhaust: a.K3, crankcase: b.K1, nozzles: b.K2, valve: b.K3, fan_relay: b.K4, fan_speed: devs['wb-mao4_9']['Channel 1 Dimming Level'] },
    c, b: { enabled: devs.buzzer.enabled, frequency: devs.buzzer.frequency === undefined ? null : devs.buzzer.frequency, pulse: pulses > 0 } });
}

const write = s => process.stdout.write(s + '\n');
const mode = process.argv[2];
if (mode === 'random') {
  const cycles = +process.argv[3]; let seed = +process.argv[4] || 1;
  const r = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
  const pick = (lo, hi) => lo + r() * (hi - lo);
  let i = {}, s = { enabled: true, targetTemp: 12, tempHyst: 0.5, targetHum: 70, humHyst: 2 }, drop = {};
  for (let n = 0; n < cycles; n++) {
    if (n % 30 === 0) {
      i = { room_temp: pick(10.5, 14), room_hum: pick(50, 90), room_dew: pick(4, 10), room_co2: pick(400, 1400), room_voc: pick(0, 900), evap_temp: pick(-2, 16), crankcase_temp: pick(2, 18), supply_temp: pick(3, 21), supply_hum: pick(50, 90), supply_dew: pick(4, 10), intake_temp: pick(10, 15), intake_hum: pick(50, 90), intake_dew: pick(3, 11), leak_input: r() > 0.01 };
      if (r() < 0.02) s = { enabled: r() > 0.3, targetTemp: pick(10, 16), tempHyst: pick(0.1, 3), targetHum: pick(60, 80), humHyst: pick(1, 15) };
      else if (!s.enabled) s = Object.assign({}, s, { enabled: true });
      drop = {};
      if (r() < 0.08) for (const k of [['room_temp','room_hum','room_dew','room_co2','room_voc'], ['evap_temp'], ['crankcase_temp'], ['supply_temp','supply_hum','supply_dew'], ['intake_temp','intake_hum','intake_dew'], ['leak_input'], ['room_temp'], ['intake_dew']][Math.floor(r() * 8)]) drop[k] = 1;
    }
    const cur = Object.assign({}, i); for (const k in drop) cur[k] = null;
    write(step(cur, s));
  }
} else if (mode === 'scenario') {
  // Длинные удержания, которых случайный трейс не даёт: каждая фаза [секунды, изменения входов, изменения настроек].
  const base = { room_temp: 12.2, room_hum: 70, room_dew: 7, room_co2: 450, room_voc: 50, evap_temp: 12, crankcase_temp: 13, supply_temp: 13, supply_hum: 70, supply_dew: 8, intake_temp: 13, intake_hum: 66, intake_dew: 7, leak_input: true };
  const set = { enabled: true, targetTemp: 12, tempHyst: 0.5, targetHum: 70, humHyst: 2 };
  const phases = [
    [600, {}, {}],
    // ККБ работает, выключение и включение: пауза простоя считается от выключения
    [400, { room_temp: 12.8, evap_temp: 7 }, {}], [30, {}, { enabled: false }], [600, {}, { enabled: true }],
    // то же при короткой работе и через протечку
    [300, {}, {}], [30, { leak_input: false }, {}], [500, { leak_input: true }, {}],
    // ККБ стоит давно, выключение не обнуляет простой
    [900, { room_temp: 12.2 }, {}], [30, {}, { enabled: false }], [60, { room_temp: 12.8 }, { enabled: true }],
    [300, { room_temp: 12.2 }, {}], [600, {}, {}],
    // осушение без холода: вентилятор уходит к минимуму, авария холодопроизводительности и зуммер
    [1500, { room_hum: 80, evap_temp: 12, intake_dew: 8 }, {}], [300, { evap_temp: 3 }, {}],
    // осушение с продувками и догревом притока
    [900, { evap_temp: 2, supply_temp: 8 }, {}], [300, { supply_temp: 10.2 }, {}], [300, { supply_temp: 11 }, {}],
    // нет холода при охлаждении, затем восстановление
    [700, { room_hum: 70, room_temp: 12.2, evap_temp: 7 }, {}], [900, { room_temp: 12.8, evap_temp: 13 }, {}], [300, { evap_temp: 7 }, {}],
    // обогрев, увлажнение, заморозка
    [700, { room_temp: 11.2 }, {}], [300, { room_temp: 12.2, room_hum: 60, evap_temp: 11 }, {}], [300, { room_temp: 12.8, room_hum: 70, evap_temp: -1 }, {}],
    // потеря датчиков по одному на длительность выше порога аварии
    [700, { room_temp: 12.2, evap_temp: 11 }, {}],
    [200, { room_temp: null, room_hum: null }, {}], [100, { room_temp: 12.2, room_hum: 70 }, {}],
    [200, { intake_temp: null, intake_dew: null }, {}], [100, { intake_temp: 13, intake_dew: 7 }, {}],
    [200, { supply_temp: null }, {}], [100, { supply_temp: 13 }, {}],
    [200, { evap_temp: null }, {}], [100, { evap_temp: 11 }, {}],
    [200, { crankcase_temp: null }, {}], [100, { crankcase_temp: 3 }, {}], [100, { crankcase_temp: 16 }, {}],
    [100, { leak_input: null }, {}], [100, { leak_input: true }, {}],
    // сброс режимов: после выключения показания внутри гистерезиса, прежний режим продолжаться не должен
    [200, { room_temp: 11.2, room_hum: 70 }, {}], [30, {}, { enabled: false }], [200, { room_temp: 11.8 }, { enabled: true }],
    [200, { room_temp: 12.0, room_hum: 60 }, {}], [30, {}, { enabled: false }], [200, { room_hum: 69 }, { enabled: true }],
    [200, { room_hum: 80 }, {}], [30, {}, { enabled: false }], [200, { room_hum: 71 }, { enabled: true }],
  ];
  const i = Object.assign({}, base), s = Object.assign({}, set);
  for (const [sec, di, ds] of phases) { Object.assign(i, di); Object.assign(s, ds); for (let t = 0; t < sec; t += 5) write(step(Object.assign({}, i), Object.assign({}, s))); }
} else if (mode === 'history') {
  const CH = { 1359: 'T', 1354: 'H', 1339: 'E', 1363: 'S', 1350: 'I', 1353: 'C', 1367: 'G', 1365: 'J' };
  const rows = zlib.gunzipSync(fs.readFileSync(process.argv[3])).toString().split('\n'), v = {}, ev = [];
  for (const l of rows) { const a = l.split(','); if (a.length < 3 || !CH[a[0]]) continue; ev.push([+a[1], CH[a[0]], +a[2].replace(/"/g, '')]); }
  const end = ev[ev.length - 1][0], from = end - (+process.argv[4]) * 86400;
  const dew = (t, h) => { const g = Math.log(Math.max(h, 1) / 100) + 17.62 * t / (243.12 + t); return 243.12 * g / (17.62 - g); };
  let idx = 0; while (ev[idx][0] < from) { v[ev[idx][1]] = ev[idx][2]; idx++; }
  for (let t = from; t <= end; t += 5) {
    while (idx < ev.length && ev[idx][0] <= t) { v[ev[idx][1]] = ev[idx][2]; idx++; }
    const ok = x => (x === undefined || x <= 0.5) ? null : x;
    write(step({ room_temp: ok(v.T), room_hum: ok(v.H), room_dew: v.T && v.H ? dew(v.T, v.H) : null, room_co2: v.C, room_voc: 50, evap_temp: v.E === undefined ? null : v.E, crankcase_temp: 13, supply_temp: ok(v.S), supply_hum: 70, supply_dew: 8, intake_temp: ok(v.I), intake_hum: 66, intake_dew: v.I && v.H ? dew(v.I, v.H) : null, leak_input: true },
      { enabled: true, targetTemp: v.G || 12, tempHyst: 0.5, targetHum: v.J || 70, humHyst: 2 }));
  }
}
