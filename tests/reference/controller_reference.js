// Базовый контроллер климата винного погреба - минимальный набор для проверки возможностей железа.
// Без ПИД, без ШИМ, без сглаживания, без адаптивной подстройки, без учета времени суток - простой
// пороговый термостат с гистерезисом. Датчики показываются сырыми, без удержания последнего достоверного.

var CTRL_ID = "WineCellar_Baseline_Controller";
var RELAY10A = "wb-mr6cu_13";
var RELAY20A = "wb-mr3_230";
var MAI6 = "wb-mai6_2";
var CELLAR_SENSOR = "wb-msw-v4_50";
var VENT_P = "wb-mao4_9";
var SUPPLY_SENSOR = "HTE.Vx-RS485_1";   // Приток: воздух ПОСЛЕ испарителя/нагревателя, идет в помещение
var INTAKE_SENSOR = "HTE.Vx-RS485_2";   // Обратка: воздух ИЗ помещения, дует НА испаритель
var GPIO = "wb-gpio";                   // Датчик протечки (поддон внутреннего блока) на входе W1_IN
var BUZZER = "buzzer";                  // Встроенный зуммер Wirenboard: enabled/frequency/volume

var CONTROL_INTERVAL = 5000; // 5 сек

// Значения по умолчанию для ячеек TempHysteresis/HumHysteresis ниже - реальные рабочие значения
// берутся из UI каждый цикл, эти константы используются только если ячейка почему-то недоступна.
var TEMP_HYST_DEFAULT = 0.5; // °C, полуширина гистерезиса термостата температуры
var HUM_HYST_DEFAULT = 3.0;  // %, полуширина гистерезиса увлажнителя

// Ниже этой температуры испарителя компрессор и клапан всегда выключены - защита от заморозки/шубы.
// Это защита оборудования, а не "точность управления" - оставлена даже в базовом минимуме.
var EVAP_MIN_TEMP = -0.5;

// Минимальное время между пуском/остановкой компрессора - защита от короткого цикла (износ, гидроудар).
// Тоже защита оборудования, не имеет отношения к точности регулирования.
var COOLING_MIN_ON_SEC = 180;
var COOLING_MIN_OFF_SEC = 480;

// Звуковое оповещение зуммером Wirenboard при протечке - прерывистый бип (звук/тишина по очереди на
// LEAK_BUZZER_BEEP_SEC), пока датчик не вернется в норму.
var LEAK_BUZZER_FREQUENCY = 3500; // Гц
var LEAK_BUZZER_VOLUME = 100;     // %
var LEAK_BUZZER_BEEP_SEC = 0.5;     // секунд звук, столько же пауза

// Авария по недостатку холодопроизводительности (например, низкое давление фреона): в осушении поиск
// скорости вентилятора снижает ее до упора в EVAP_FAN_MIN, пытаясь охладить испаритель сильнее (меньше
// поток воздуха - меньше тепла приносится потоком - холоднее испаритель при той же мощности компрессора).
// Если вентилятор уже у пола, а испаритель все равно не опускается до целевой полосы дольше
// REFRIGERANT_FAULT_MIN - это компрессор физически не тянет, а не что поиск еще не успел. Зуммер здесь
// на другой частоте, чем у протечки, чтобы различать аварии на слух, и коротким бипом раз в цикл
// (CONTROL_INTERVAL), а не прерывистым тоном как у протечки.
var REFRIGERANT_FAULT_FAN_MARGIN = 2.0;    // %, допуск от EVAP_FAN_MIN, чтобы засчитать "у пола"
var REFRIGERANT_FAULT_MIN = 15.0;          // минут подряд у пола без выхода в целевую полосу
var REFRIGERANT_FAULT_BUZZER_FREQUENCY = 1800; // Гц
var REFRIGERANT_FAULT_BUZZER_VOLUME = 100;     // %
var REFRIGERANT_FAULT_BEEP_ON_MS = 500;        // мс звук из каждого цикла (CONTROL_INTERVAL) в остальное - тишина

// Качество воздуха - приоритетное, но не исключительное условие для вытяжки (см. блок вытяжки в
// controlLoop): включает ее независимо от текущего режима, не отменяя остальные правила (осушение/
// увлажнение/гистерезис влажности), когда воздух в норме.
var CO2_EXHAUST_THRESHOLD = 1200.0;  // ppm
var VOC_EXHAUST_THRESHOLD = 800.0;   // ppb

// Термостат температуры реагирует не на сырой датчик в погребе, а на расчетное значение: датчик в
// погребе (специализированный сенсор условий помещения) с небольшой примесью обратки (усредняет по
// потоку воздуха, но достоверна только пока реально движется - см. fanWasOnLastCycle ниже). Пока
// вентилятор не работал в прошлом цикле, обратка может быть застоявшейся - используется чистый датчик
// в погребе (вес 100%). При остановке вентилятора (переход fanWasOnLastCycle true->false) effectiveRoomTemp
// скачком теряет вклад обратки за один цикл; вес обратки (10%) выбран небольшим, чтобы масштаб этого
// скачка был некритичным для термостата.
var EFFECTIVE_TEMP_ROOM_WEIGHT = 0.90;

// Авария "ККБ включен, а холода нет": клапан открыт, а испаритель долго остается теплым. В нормальном
// цикле он за минуты падает до 6-8°C, поэтому NO_COOLING_EVAP_TEMP выбран с запасом. Срабатывает в
// любом режиме (REFRIGERANT_FAULT выше проверяется только при осушении) и только сообщает - логику
// охлаждения не меняет.
var NO_COOLING_EVAP_TEMP = 10.0; // °C, испаритель не ниже этой температуры при открытом клапане
var NO_COOLING_MIN = 10.0;       // минут подряд, прежде чем объявить аварию

// Пропавший датчик: значения вне этих границ считаются отсутствующими, а не нулем (раньше отсутствующий
// датчик читался как 0°C и термостат просил обогрев). Погреб ниже 1°C физически не ожидается.
var ROOM_TEMP_VALID_MIN = 1.0;
var INTAKE_TEMP_VALID_MIN = 1.0; // сбой чтения датчика обратки - ровно 0 °C
var ROOM_TEMP_VALID_MAX = 60.0;
var ROOM_HUM_VALID_MIN = 1.0;
var ROOM_HUM_VALID_MAX = 100.0;
var SENSOR_FAULT_SEC = 120; // секунд без данных, прежде чем объявить аварию - перезапуск драйвера короче

var CRANKCASE_HEAT_ON_TEMP = 5.0;
var CRANKCASE_HEAT_OFF_TEMP = 15.0;

// Защита пуска контура охлаждения применяется только при переходе ККБ ВЫКЛ->ВКЛ, не при переключении
// клапана, пока ККБ уже работает (см. compressorChangeMs ниже - если компрессор уже давно работает,
// задержка считается пройденной, повторно не ждем):
// 1) картер должен быть прогрет до пуска - иначе масло может быть разбавлено мигрировавшим за время
//    простоя хладагентом, риск гидроудара при запуске. Порог - тот же CRANKCASE_HEAT_ON_TEMP, ниже
//    которого и так уже включается штатный подогрев картера, чтобы пороги не могли разойтись.
// 2) после пуска ККБ - пауза перед открытием клапана, чтобы компрессор успел выйти на рабочий режим
//    (стабилизировать давление всасывания/нагнетания) прежде чем через него пойдет хладагент.
var CRANKCASE_MIN_COMPRESSOR_START_TEMP = CRANKCASE_HEAT_ON_TEMP;
var COMPRESSOR_STARTUP_DELAY_SEC = 30;

// Скорость вентилятора в обогреве - фиксированное значение. В охлаждении/осушении/увлажнении скорость
// считает своя собственная логика (см. ниже), сюда не относится.
var HEATING_FAN_SPEED = 80.0;

// Реген при осушении: тэн (то же реле K2, что и в ОБОГРЕВЕ, но независимо от него - см. dehumReheatLatch
// ниже) догревает СЛИШКОМ холодный приток, пока идет ОСУШЕНИЕ. Это не обогрев помещения - подогретый
// (но еще холодный) осушенный воздух при той же влагосодержании дает заметно более низкую относительную
// влажность, чем холодный - грея приток, ускоряется осушение на уровне помещения, а не просто
// устраняется дискомфорт. Гистерезис - чтобы реле не дребезжало на границе порога.
var DEHUM_MIN_SUPPLY_TEMP = 9.5; // °C
var DEHUM_REHEAT_HYST = 1.0;     // °C

// Периодическая продувка испарителя при осушении: резкий скачок скорости вентилятора механически
// сбивает конденсат, скопившийся на сотах испарителя, в поддон - вместо того чтобы он частично
// испарялся обратно в проходящий поток. Если испаритель непрерывно держится ниже точки росы дольше
// DEHUM_PURGE_TRIGGER_MIN (конденсат успевает накопиться) - вентилятор принудительно поднимается до
// DEHUM_PURGE_FAN_SPEED на DEHUM_PURGE_DURATION_SEC, приостановив обычный пошаговый поиск скорости на
// это время. Вытяжка на время продувки выключена, чтобы весь всплеск влажности шел в помещение, а не
// наружу.
var DEHUM_PURGE_TRIGGER_MIN = 3.0;   // минут непрерывно ниже точки росы, прежде чем запустить продувку
var DEHUM_PURGE_DURATION_SEC = 60;   // секунд длится продувка
var DEHUM_PURGE_FAN_SPEED = 70.0;    // %, скорость вентилятора во время продувки

// Охлаждение по температуре и осушение - МОНОПОЛИЯ: делят один и тот же компрессор/испаритель/клапан,
// поэтому работают только по очереди, никогда одновременно (см. thermalMode ниже - ОСУШЕНИЕ его
// полноценное третье состояние, а не отдельный параллельный флаг). Пока владеет осушение - температура
// испарителя удерживается между DEHUM_EVAP_MIN_TEMP (0°C, ниже - риск намерзания) и (точка росы обратки
// минус DEHUM_DEW_MARGIN). Отступ нужен потому, что скорость конденсации пропорциональна тому, НАСКОЛЬКО
// испаритель холоднее точки росы, а не факту "холоднее или нет". Пока владеет чистое охлаждение по
// температуре - наоборот, воздух притока держим не ниже точки росы обратки, см. COOL_FAN_MIN.
// Обе полосы держатся ОДНОЙ и той же скоростью вентилятора (evapFanSpeed ниже), без ПИД, простым
// пошаговым поиском - общая переменная означает отсутствие скачка при переключении между ними.
var DEHUM_EVAP_MIN_TEMP = 0.0;
var DEHUM_DEW_MARGIN = 2.0; // °C, отступ вниз от точки росы для верхнего порога полосы осушения
// Чистое охлаждение ориентируется на приток, а не на датчик испарителя: при работе контура тело испарителя
// в точке датчика на 2 °C теплее воздуха за ним (7.3 против 5.2), поэтому испаритель "выше точки росы", а
// влага конденсируется и за цикл влажность падала на 8 %. Чем больше поток, тем теплее испаритель и меньше
// осушение. Вентилятор в закрытой техкомнате не слышен, поэтому нижний предел высокий.
var COOL_FAN_MIN = 70.0;    // %, с этой скорости охлаждение стартует и ниже не опускается
var COOL_EARLY_HUMIDIFY_ON = false; // при работающем охлаждении увлажнять с падения на COOL_HUMIDIFY_DROP
var COOL_HUMIDIFY_DROP = 1.0;
var COOL_SUPPLY_MIN_MARGIN = 1.8; // °C, приток не холоднее точки росы обратки плюс столько - иначе поток растёт
var COOL_SUPPLY_BAND = 2.0; // °C, приток выше этого запаса ещё на столько - поток можно уменьшать
// Шаг увеличен с 1.0 до 3.0 - при старте цикла с низкой унаследованной evapFanSpeed прежний шаг разгонял
// вентилятор до нужной скорости десятками минут, и все это время испаритель мог оставаться ниже точки
// росы (реально осушая воздух при "чистом" охлаждении), пока поиск не успевал его нагнать.
var EVAP_FAN_STEP = 3.0;   // %, шаг изменения скорости вентилятора за цикл (5 сек)
var EVAP_FAN_MIN = 10.0;   // %, не даем вентилятору упасть слишком низко даже в поиске

function toNumber(value, fallback) {
    var n = parseFloat(value);
    return isNaN(n) ? fallback : n;
}

// Значение датчика или null, если его нет либо оно вне допустимых границ.
function readValid(value, min, max) {
    var n = parseFloat(value);
    return (isNaN(n) || n < min || n > max) ? null : n;
}

function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
}

function logEvent(level, code, message) {
    log(level + " " + code + ": " + message);
}

// Состояние между циклами - минимум, необходимый для гистерезиса и защиты от короткого цикла.
var tempDemand = "ОЖИДАНИЕ";    // ОБОГРЕВ | ОХЛАЖДЕНИЕ | ОЖИДАНИЕ - чистое желание по температуре (без монополии по осушению)
var thermalMode = "ОЖИДАНИЕ";   // ОБОГРЕВ | ОСУШЕНИЕ | ОХЛАЖДЕНИЕ | ОЖИДАНИЕ - монополия, см. константы выше
var humidityMode = "ОЖИДАНИЕ";  // УВЛАЖНЕНИЕ | ОСУШЕНИЕ | ОЖИДАНИЕ - "хочет" ли влажность осушения/увлажнения
var compressorState = false;  // текущее фактическое состояние ККБ (K1)
var compressorChangeMs = 0;   // момент последнего изменения compressorState (пуска или останова)
var valveState = false;       // текущее фактическое состояние клапана охлаждения (K3) - см. блок защиты пуска
var fanWasOnLastCycle = false; // fanOn с прошлого цикла - для достоверности обратки в effectiveRoomTemp
var humidifyState = false;
var evapFanSpeed = 60.0;      // скорость вентилятора при владении испарителем (осушение или чистое охлаждение)
var exhaustHumidityLatch = false; // защелка "вытяжка хочет сработать по влажности" - см. блок вытяжки ниже
var dehumReheatLatch = false; // защелка "тэн догревает приток при осушении" - см. блок регена ниже
var evapBelowDewSinceMs = 0;  // момент начала текущей непрерывной серии evapTemp < точки росы (0 = не идет)
var purgeActive = false;      // идет ли сейчас периодическая продувка испарителя
var purgeStartMs = 0;         // момент начала текущей продувки
var crankcaseState = false;
var buzzerBeepOn = false;     // текущая фаза прерывистого бипа зуммера при протечке (звук/тишина)
var buzzerPhaseChangeMs = 0;  // момент последней смены фазы бипа
var refrigerantFaultStuckSinceMs = 0; // момент начала текущей непрерывной серии "вентилятор у пола, испаритель все еще теплый"
var noCoolingSinceMs = 0;     // момент начала текущей непрерывной серии "клапан открыт, испаритель теплый"
var sensorLostSinceMs = 0;    // момент начала текущей непрерывной серии "нет данных датчика"

defineVirtualDevice(CTRL_ID, {
    title: "Базовый контроллер климата винного погреба",
    cells: {
        "SystemEnabled": { type: "switch", readonly: false, order: 1, value: true, title: "Включение установки" },
        "TargetTemp": { type: "value", readonly: false, order: 2, value: 12.5, units: "deg C", precision: 0.1, min: 10, max: 16, title: "Уставка температуры" },
        "TempHysteresis": { type: "value", readonly: false, order: 3, value: 0.5, units: "deg C", precision: 0.1, min: 0.1, max: 3.0, title: "Гистерезис температуры (полуширина, ±)" },
        "TargetHum": { type: "value", readonly: false, order: 4, value: 70, units: "%", precision: 1, min: 60, max: 80, title: "Уставка влажности" },
        "HumHysteresis": { type: "value", readonly: false, order: 5, value: 3.0, units: "%", precision: 0.5, min: 1.0, max: 15.0, title: "Гистерезис влажности (полуширина, ±)" },
        "Status": { type: "text", readonly: true, order: 6, value: "", title: "Термостат" },
        "Fan010": { type: "value", readonly: true, order: 7, value: 0, units: "%", precision: 1, title: "Текущая скорость вентилятора" },

        // ===== Входы: показания датчиков, в порядке физического потока воздуха =====
        // Погреб -> обратка -> испаритель/картер -> приток -> обратно в погреб.
        "RoomTemp": { type: "value", readonly: true, order: 10, value: 0, units: "deg C", precision: 0.1, title: "Погреб: температура" },
        "RoomHum": { type: "value", readonly: true, order: 11, value: 0, units: "%", precision: 1, title: "Погреб: влажность" },
        "RoomDewPoint": { type: "value", readonly: true, order: 12, value: 0, units: "deg C", precision: 0.1, title: "Погреб: точка росы" },
        "RoomCO2": { type: "value", readonly: true, order: 13, value: 0, units: "ppm", precision: 1, title: "Погреб: CO2" },
        "RoomVOC": { type: "value", readonly: true, order: 14, value: 0, units: "ppb", precision: 1, title: "Погреб: качество воздуха (VOC)" },
        "RoomSound": { type: "value", readonly: true, order: 15, value: 0, units: "dB", precision: 1, title: "Погреб: уровень шума" },
        "RoomIlluminance": { type: "value", readonly: true, order: 16, value: 0, units: "lux", precision: 0, title: "Погреб: освещенность" },
        "RoomMotion": { type: "value", readonly: true, order: 17, value: 0, precision: 2, title: "Погреб: датчик движения" },

        "IntakeTemp": { type: "value", readonly: true, order: 20, value: 0, units: "deg C", precision: 0.1, title: "Обратка (из помещения): температура" },
        "IntakeHum": { type: "value", readonly: true, order: 21, value: 0, units: "%", precision: 1, title: "Обратка (из помещения): влажность" },
        "IntakeDewPoint": { type: "value", readonly: true, order: 22, value: 0, units: "deg C", precision: 0.1, title: "Обратка (из помещения): точка росы" },

        "EvapTemp": { type: "value", readonly: true, order: 25, value: 0, units: "deg C", precision: 0.1, title: "Испаритель: температура" },
        "CrankcaseTemp": { type: "value", readonly: true, order: 26, value: 0, units: "deg C", precision: 0.1, title: "Картер компрессора: температура" },

        "SupplyTemp": { type: "value", readonly: true, order: 30, value: 0, units: "deg C", precision: 0.1, title: "Приток (в помещение): температура" },
        "SupplyHum": { type: "value", readonly: true, order: 31, value: 0, units: "%", precision: 1, title: "Приток (в помещение): влажность" },
        "SupplyDewPoint": { type: "value", readonly: true, order: 32, value: 0, units: "deg C", precision: 0.1, title: "Приток (в помещение): точка росы" },

        // ===== Выходы: состояние логики и реле =====
        "CoolingActive": { type: "switch", readonly: true, order: 40, value: false, title: "Охлаждение активно" },
        "HeatingActive": { type: "switch", readonly: true, order: 41, value: false, title: "Обогрев активен" },
        "Humidifying": { type: "switch", readonly: true, order: 42, value: false, title: "Увлажнение активно" },
        "Dehumidifying": { type: "switch", readonly: true, order: 43, value: false, title: "Осушение активно" },
        "IdleActive": { type: "switch", readonly: true, order: 44, value: true, title: "Простой (ожидание)" },
        "PurgeActive": { type: "switch", readonly: true, order: 45, value: false, title: "Продувка испарителя активна" },
        "FreezeProtect": { type: "switch", readonly: true, order: 46, value: false, title: "Защита от заморозки испарителя" },
        "LeakDetected": { type: "switch", readonly: true, order: 47, value: false, title: "Протечка (поддон внутреннего блока)" },
        "RefrigerantFault": { type: "switch", readonly: true, order: 48, value: false, title: "Авария: недостаточная холодопроизводительность" },
        "NoCoolingFault": { type: "switch", readonly: true, order: 49, value: false, title: "Авария: ККБ включен, а холода нет" },
        "SensorFault": { type: "switch", readonly: true, order: 59, value: false, title: "Авария: нет данных датчиков" },

        "OutdoorUnit": { type: "switch", readonly: true, order: 50, value: false, title: "Реле: наружный блок (ККБ)" },
        "ValveRelay": { type: "switch", readonly: true, order: 51, value: false, title: "Реле: клапан охлаждения" },
        "HeaterRelay": { type: "switch", readonly: true, order: 52, value: false, title: "Реле: нагреватель" },
        "NozzlesRelay": { type: "switch", readonly: true, order: 53, value: false, title: "Реле: клапан увлажнения" },
        "FanRelay": { type: "switch", readonly: true, order: 54, value: false, title: "Реле: пуск вентилятора" },
        "Crankcase": { type: "switch", readonly: true, order: 55, value: false, title: "Реле: подогрев картера" },
        "ExhaustRelay": { type: "switch", readonly: true, order: 56, value: false, title: "Реле: вытяжка" },
    }
});

function controlLoop() {
    try {
        var ctrl = dev[CTRL_ID];
        if (!ctrl) return;

        var relay10A = dev[RELAY10A];
        var relay20A = dev[RELAY20A];
        var vent_p = dev[VENT_P];
        var mai6 = dev[MAI6];
        var cellar = dev[CELLAR_SENSOR];
        var supplyDev = dev[SUPPLY_SENSOR];
        var intakeDev = dev[INTAKE_SENSOR];
        var now = new Date().getTime();

        // Подогрев картера работает ВСЕГДА, независимо от SystemEnabled - масло не должно оставаться
        // холодным/разбавленным хладагентом даже при отключенной системе.
        // Без данных подогрев сохраняет последнее состояние, а пуск ККБ блокирует проверка картера ниже
        // (crankcaseTemp = 0 ниже порога пуска).
        var crankcaseRaw = readValid(mai6 && mai6["IN 1 P Temperature"], -40, 150);
        var crankcaseValid = crankcaseRaw !== null;
        var crankcaseTemp = crankcaseValid ? crankcaseRaw : 0;
        if (!crankcaseValid) {
            // состояние подогрева не меняем
        } else if (crankcaseState && crankcaseTemp >= CRANKCASE_HEAT_OFF_TEMP) {
            crankcaseState = false;
        } else if (!crankcaseState && crankcaseTemp <= CRANKCASE_HEAT_ON_TEMP) {
            crankcaseState = true;
        }
        if (relay10A) relay10A["K1"] = crankcaseState;
        if (crankcaseValid) ctrl["CrankcaseTemp"] = crankcaseTemp;

        // Вытяжка по CO2/VOC тоже работает ВСЕГДА, независимо от SystemEnabled - той же природы защита,
        // что и подогрев картера: про безопасность воздуха в помещении, а не про климат-контроль, который
        // при выключенной системе действительно должен быть остановлен. Влажностные/режимные правила
        // вытяжки (ниже по коду, внутри блока SystemEnabled) без остальной системы теряют смысл и
        // остаются выключенными вместе с ней - независимо только CO2/VOC.
        var roomCO2 = toNumber(cellar && cellar["CO2"], 0);
        var roomVOC = toNumber(cellar && cellar["Air Quality (VOC)"], 0);
        var airQualityBad = (roomCO2 > CO2_EXHAUST_THRESHOLD) || (roomVOC > VOC_EXHAUST_THRESHOLD);
        if (relay20A) relay20A["K3"] = airQualityBad;
        if (readValid(cellar && cellar["CO2"], 0, 100000) !== null) ctrl["RoomCO2"] = roomCO2;
        if (readValid(cellar && cellar["Air Quality (VOC)"], 0, 100000) !== null) ctrl["RoomVOC"] = roomVOC;
        ctrl["ExhaustRelay"] = airQualityBad;

        // Датчик протечки (поддон внутреннего блока) - нормально замкнутый, при протечке размыкает
        // цепь. Полярность входа: норма = 1, протечка (разомкнут) = 0. Читается всегда, независимо от
        // SystemEnabled, чтобы статус был виден и при выключенной системе; если устройство wb-gpio или
        // сам вход недоступны, протечка считается отсутствующей. Обнаруженная протечка принудительно отключает
        // систему (см. ниже, тот же путь, что и ручное выключение) - не защелка, отключение снимается
        // автоматически, как только контакт снова замкнется.
        var gpio = dev[GPIO];
        var leakInput = gpio ? gpio["W1_IN"] : null;
        var leakDetected = leakInput !== null && leakInput !== undefined && !leakInput;
        ctrl["LeakDetected"] = leakDetected;

        // Зуммер: прерывистый бип, пока leakDetected активен, отключается автоматически вместе с ним.
        var buzzer = dev[BUZZER];
        if (leakDetected) {
            if (now - buzzerPhaseChangeMs >= LEAK_BUZZER_BEEP_SEC * 1000) {
                buzzerBeepOn = !buzzerBeepOn;
                buzzerPhaseChangeMs = now;
            }
            if (buzzer) {
                buzzer["frequency"] = LEAK_BUZZER_FREQUENCY;
                buzzer["volume"] = LEAK_BUZZER_VOLUME;
                buzzer["enabled"] = buzzerBeepOn;
            }
        } else {
            buzzerBeepOn = false;
            buzzerPhaseChangeMs = 0;
            if (buzzer) buzzer["enabled"] = false;
        }

        var systemEnabled = !!ctrl["SystemEnabled"] && !leakDetected;
        if (!systemEnabled) {
            try {
                if (relay10A) { relay10A["K2"] = false; relay10A["K3"] = false; relay10A["K4"] = false; }
                // K3 на relay20A (вытяжка) сознательно НЕ трогаем - им управляет независимая проверка
                // CO2/VOC выше, до этой проверки SystemEnabled.
                if (relay20A) { relay20A["K1"] = false; relay20A["K2"] = false; }
                if (vent_p) vent_p["Channel 1 Dimming Level"] = 0;
            } catch (e) {
                logEvent("ERROR", "SYSTEM", "Ошибка отключения оборудования: " + e.message);
            }
            ctrl["Status"] = leakDetected ? "ПРОТЕЧКА - система отключена" : "Система отключена";
            ctrl["CoolingActive"] = false;
            ctrl["HeatingActive"] = false;
            ctrl["Humidifying"] = false;
            ctrl["Dehumidifying"] = false;
            ctrl["IdleActive"] = false;
            ctrl["PurgeActive"] = false;
            ctrl["FreezeProtect"] = false;
            ctrl["RefrigerantFault"] = false;
            ctrl["NoCoolingFault"] = false;
            ctrl["SensorFault"] = false;
            ctrl["Fan010"] = 0;
            ctrl["Crankcase"] = !!(relay10A && relay10A["K1"]);
            ctrl["OutdoorUnit"] = false;
            ctrl["ValveRelay"] = false;
            ctrl["HeaterRelay"] = false;
            ctrl["NozzlesRelay"] = false;
            ctrl["FanRelay"] = false;
            // ExhaustRelay НЕ сбрасываем - уже отражает независимое решение по CO2/VOC выше.
            fanWasOnLastCycle = false;
            exhaustHumidityLatch = false;
            dehumReheatLatch = false;
            purgeActive = false;
            evapBelowDewSinceMs = 0;
            refrigerantFaultStuckSinceMs = 0;
            noCoolingSinceMs = 0;
            sensorLostSinceMs = 0;
            // Если компрессор реально работал прямо перед выключением, этот момент и есть настоящий останов:
            // защита от короткого цикла (COOLING_MIN_OFF_SEC) должна считаться от него, а не от времени
            // последнего пуска - иначе при быстром выключении/включении компрессор перезапустился бы без паузы
            // на выравнивание фреона. Если он и так стоял, время не трогаем, чтобы не обнулять накопленный простой.
            if (compressorState) {
                compressorChangeMs = now;
            }
            // Выключение/включение должно давать чистый старт из ОЖИДАНИЯ, а не продолжать прежний режим.
            tempDemand = "ОЖИДАНИЕ";
            humidityMode = "ОЖИДАНИЕ";
            thermalMode = "ОЖИДАНИЕ";
            // ККБ и клапан уже физически обесточены выше - явно сбрасываем compressorState/valveState,
            // иначе при повторном включении системы задержка пуска компрессора считалась бы уже
            // пройденной (по старому compressorChangeMs), и клапан открылся бы одновременно с пуском
            // ККБ, в обход защиты выше.
            compressorState = false;
            valveState = false;
            return;
        }

        // ===== Чтение всех датчиков - сырые значения, без сглаживания и без удержания последнего
        // достоверного показания: цель именно увидеть реальное, неприглаженное поведение железа. Пропавший
        // датчик - отдельный случай: его ячейки не перезаписываются нулем, а решения по нему не принимаются. =====
        var roomValid = readValid(cellar && cellar["Temperature"], ROOM_TEMP_VALID_MIN, ROOM_TEMP_VALID_MAX) !== null &&
            readValid(cellar && cellar["Humidity"], ROOM_HUM_VALID_MIN, ROOM_HUM_VALID_MAX) !== null;
        var intakeValid = readValid(intakeDev && intakeDev["air_temperature"], INTAKE_TEMP_VALID_MIN, 80) !== null &&
            readValid(intakeDev && intakeDev["dew_point_temperature"], -60, 80) !== null;
        var supplyValid = readValid(supplyDev && supplyDev["air_temperature"], -40, 80) !== null;
        var evapValid = readValid(mai6 && mai6["IN 3 Temperature"], -40, 80) !== null;
        var roomTemp = toNumber(cellar && cellar["Temperature"], 0);
        var roomHum = toNumber(cellar && cellar["Humidity"], 0);
        var roomDew = toNumber(cellar && cellar["Dew Point"], 0);
        // roomCO2/roomVOC уже прочитаны и записаны выше (независимо от SystemEnabled, см. вытяжку).
        var roomSound = toNumber(cellar && cellar["Sound Level"], 0);
        var roomIlluminance = toNumber(cellar && cellar["Illuminance"], 0);
        var roomMotion = toNumber(cellar && cellar["Current Motion"], 0);

        var intakeTemp = toNumber(intakeDev && intakeDev["air_temperature"], 0);
        var intakeHum = toNumber(intakeDev && intakeDev["relative_humidity"], 0);
        var intakeDewPoint = toNumber(intakeDev && intakeDev["dew_point_temperature"], 0);

        var evapTemp = toNumber(mai6 && mai6["IN 3 Temperature"], 0);

        var supplyTemp = toNumber(supplyDev && supplyDev["air_temperature"], 0);
        var supplyHum = toNumber(supplyDev && supplyDev["relative_humidity"], 0);
        var supplyDewPoint = toNumber(supplyDev && supplyDev["dew_point_temperature"], 0);

        if (roomValid) {
            ctrl["RoomTemp"] = roomTemp;
            ctrl["RoomHum"] = roomHum;
            ctrl["RoomDewPoint"] = roomDew;
            // RoomCO2/RoomVOC уже записаны выше.
            ctrl["RoomSound"] = roomSound;
            ctrl["RoomIlluminance"] = roomIlluminance;
            ctrl["RoomMotion"] = roomMotion;
        }
        if (intakeValid) {
            ctrl["IntakeTemp"] = intakeTemp;
            ctrl["IntakeHum"] = intakeHum;
            ctrl["IntakeDewPoint"] = intakeDewPoint;
        }
        if (evapValid) ctrl["EvapTemp"] = evapTemp;
        if (supplyValid) {
            ctrl["SupplyTemp"] = supplyTemp;
            ctrl["SupplyHum"] = supplyHum;
            ctrl["SupplyDewPoint"] = supplyDewPoint;
        }

        var sensorsLost = !roomValid || !intakeValid || !supplyValid || !evapValid || !crankcaseValid;
        if (!sensorsLost) {
            sensorLostSinceMs = 0;
        } else if (!sensorLostSinceMs) {
            sensorLostSinceMs = now;
        }
        var sensorFault = !!sensorLostSinceMs && (now - sensorLostSinceMs >= SENSOR_FAULT_SEC * 1000);
        ctrl["SensorFault"] = sensorFault;

        var targetTemp = toNumber(ctrl["TargetTemp"], 12.5);
        var tempHyst = clamp(toNumber(ctrl["TempHysteresis"], TEMP_HYST_DEFAULT), 0.1, 3.0);
        var targetHum = toNumber(ctrl["TargetHum"], 70);
        var humHyst = clamp(toNumber(ctrl["HumHysteresis"], HUM_HYST_DEFAULT), 1.0, 15.0);

        // Расчетная температура для термостата: датчик в погребе + небольшая примесь обратки (см.
        // комментарий у EFFECTIVE_TEMP_ROOM_WEIGHT выше). Обратка подмешивается только если вентилятор
        // реально работал в ПРОШЛОМ цикле (fanWasOnLastCycle) - иначе в коробе застоявшийся воздух и ее
        // показание не отражает реальную обратку. Используется состояние с прошлого цикла, а не
        // текущего: fanOn этого цикла еще не решен (он зависит от thermalMode, который зависит от
        // effectiveRoomTemp).
        var effectiveRoomTemp = (fanWasOnLastCycle && intakeValid)
            ? (EFFECTIVE_TEMP_ROOM_WEIGHT * roomTemp + (1 - EFFECTIVE_TEMP_ROOM_WEIGHT) * intakeTemp)
            : roomTemp;

        // ===== Гистерезис термостата: включение (переход из ОЖИДАНИЕ в ОБОГРЕВ/ОХЛАЖДЕНИЕ) происходит
        // при отклонении от уставки на полный гистерезис, а выключение - ровно при достижении самой
        // уставки, а не раньше и не на противоположном пороге. Защелка: после включения состояние
        // удерживается, пока не будет пересечена сама уставка (не порог включения), и только тогда
        // возвращается в ОЖИДАНИЕ. =====
        if (tempDemand === "ОБОГРЕВ") {
            if (effectiveRoomTemp >= targetTemp) {
                tempDemand = "ОЖИДАНИЕ";
            }
        } else if (tempDemand === "ОХЛАЖДЕНИЕ") {
            if (effectiveRoomTemp <= targetTemp) {
                tempDemand = "ОЖИДАНИЕ";
            }
        } else {
            if (effectiveRoomTemp < targetTemp - tempHyst) {
                tempDemand = "ОБОГРЕВ";
            } else if (effectiveRoomTemp > targetTemp + tempHyst) {
                tempDemand = "ОХЛАЖДЕНИЕ";
            }
        }

        // Та же защелка для влажности - "хочет" ли она осушения/увлажнения. Сама по себе еще ничего не
        // включает - решение только про желание, монополия учитывается ниже в thermalMode.
        if (humidityMode === "ОСУШЕНИЕ") {
            if (roomHum <= targetHum) {
                humidityMode = "ОЖИДАНИЕ";
            }
        } else if (humidityMode === "УВЛАЖНЕНИЕ") {
            if (roomHum >= targetHum) {
                humidityMode = "ОЖИДАНИЕ";
            }
        } else {
            if (roomHum > targetHum + humHyst) {
                humidityMode = "ОСУШЕНИЕ";
            } else if (roomHum < targetHum - humHyst) {
                humidityMode = "УВЛАЖНЕНИЕ";
            } else if (COOL_EARLY_HUMIDIFY_ON && compressorState && thermalMode === "ОХЛАЖДЕНИЕ"
                       && roomHum <= targetHum - COOL_HUMIDIFY_DROP) {
                humidityMode = "УВЛАЖНЕНИЕ";
            }
        }

        // Без данных о погребе нет оснований ни греть, ни охлаждать, ни менять влажность.
        if (!roomValid) {
            tempDemand = "ОЖИДАНИЕ";
            humidityMode = "ОЖИДАНИЕ";
        }

        // ===== Термостат: МОНОПОЛИЯ - охлаждение по температуре и осушение делят один и тот же
        // компрессор/испаритель/клапан и не могут работать одновременно, поэтому решение принимается
        // ОДНИМ приоритетным списком поверх уже готовых tempDemand/humidityMode, а не напрямую порогами.
        // Порядок приоритета: ОБОГРЕВ (греть и осушать/охлаждать одновременно бессмысленно, обогрев
        // побеждает всегда) > ОСУШЕНИЕ (важнее рутинного охлаждения по температуре) > ОХЛАЖДЕНИЕ >
        // ОЖИДАНИЕ. От дребезга защищает отдельный таймер короткого цикла ниже (COOLING_MIN_ON/OFF_SEC).
        if (tempDemand === "ОБОГРЕВ") {
            thermalMode = "ОБОГРЕВ";
        } else if (humidityMode === "ОСУШЕНИЕ") {
            thermalMode = "ОСУШЕНИЕ";
        } else if (tempDemand === "ОХЛАЖДЕНИЕ") {
            thermalMode = "ОХЛАЖДЕНИЕ";
        } else {
            thermalMode = "ОЖИДАНИЕ";
        }

        // Защита компрессора от короткого цикла - желаемое состояние применяется только после того,
        // как текущее продержалось минимально необходимое время.
        var compressorDesired = evapValid && (thermalMode === "ОХЛАЖДЕНИЕ" || thermalMode === "ОСУШЕНИЕ");
        // Пуск (не остановка) блокируется, если картер еще недостаточно прогрет - см. константы выше.
        // Подогрев картера идет независимо (блок выше по коду), здесь просто ждем.
        var compressorWaitingForCrankcase = false;
        if (compressorDesired && !compressorState && crankcaseTemp < CRANKCASE_MIN_COMPRESSOR_START_TEMP) {
            compressorDesired = false;
            compressorWaitingForCrankcase = true;
        }
        if (compressorDesired !== compressorState) {
            var holdSec = compressorState ? COOLING_MIN_ON_SEC : COOLING_MIN_OFF_SEC;
            if (now - compressorChangeMs >= holdSec * 1000) {
                compressorState = compressorDesired;
                compressorChangeMs = now;
                if (compressorState) {
                    logEvent("INFO", "COMPRESSOR", "Пуск ККБ, клапан откроется через " + COMPRESSOR_STARTUP_DELAY_SEC + " сек");
                }
            }
        }

        // Жесткая защита от заморозки - имеет приоритет над защитой от короткого цикла.
        var freezeProtect = evapValid && (evapTemp <= EVAP_MIN_TEMP);
        // Без датчика испарителя защита от заморозки слепа - останавливаем так же немедленно.
        if (!evapValid && compressorState) {
            compressorState = false;
            compressorChangeMs = now;
            logEvent("WARN", "SENSOR", "Нет данных датчика испарителя, охлаждение остановлено");
        }
        if (freezeProtect && compressorState) {
            compressorState = false;
            compressorChangeMs = now;
            logEvent("WARN", "FREEZE", "Защита испарителя: " + evapTemp.toFixed(2) + "°C, охлаждение остановлено");
        }

        // ===== Защита пуска контура: клапан открывается не сразу вместе с ККБ, а только после того, как
        // компрессор непрерывно проработал COMPRESSOR_STARTUP_DELAY_SEC - см. константы выше. Если ККБ
        // уже давно работает (обычный случай при переключении ОХЛАЖДЕНИЕ<->ОСУШЕНИЕ монополией, когда
        // компрессор не останавливается) - задержка уже пройдена, клапан открывается немедленно.
        var compressorStartupPending = compressorState && (now - compressorChangeMs < COMPRESSOR_STARTUP_DELAY_SEC * 1000);
        valveState = compressorState && !compressorStartupPending;

        var heatingOn = (thermalMode === "ОБОГРЕВ");

        // ===== Реген при осушении: тэн догревает приток, если он СЛИШКОМ холодный - см. комментарий у
        // DEHUM_MIN_SUPPLY_TEMP выше. Независимо от heatingOn/ОБОГРЕВА - это не режим помещения, а защита
        // притока именно во время осушения. Гистерезис: включается ниже порога, выключается только выше
        // порог+DEHUM_REHEAT_HYST, чтобы реле не дребезжало на границе.
        if (thermalMode === "ОСУШЕНИЕ" && supplyValid) {
            if (dehumReheatLatch) {
                dehumReheatLatch = (supplyTemp < DEHUM_MIN_SUPPLY_TEMP + DEHUM_REHEAT_HYST);
            } else {
                dehumReheatLatch = (supplyTemp < DEHUM_MIN_SUPPLY_TEMP);
            }
        } else {
            dehumReheatLatch = false;
        }

        // ===== Испаритель: клапан охлаждения открывается по стадиям пуска (valveState выше), отдельно
        // им больше не управляем. Температуру испарителя держим ОДНОЙ и той же скоростью вентилятора
        // (evapFanSpeed), простым пошаговым поиском без ПИД, но в разной полосе в зависимости от того,
        // кто сейчас монопольно владеет испарителем: осушение - между DEHUM_EVAP_MIN_TEMP (0°C) и
        // (точкой росы обратки минус DEHUM_DEW_MARGIN) - см. комментарий у констант, почему нужны
        // отступы; чистое охлаждение - приток не ниже точки росы обратки, см. COOL_FAN_MIN. Работает
        // только когда клапан реально открыт (valveState) - до этого хладагент еще не течет, показания
        // не отражают работу контура.
        var dehumActive = (thermalMode === "ОСУШЕНИЕ") && valveState;
        var coolingOnlyActive = (thermalMode === "ОХЛАЖДЕНИЕ") && valveState;

        // ===== Периодическая продувка испарителя при осушении - см. комментарий у DEHUM_PURGE_* выше. =====
        if (dehumActive) {
            // Отслеживаем непрерывную серию "испаритель ниже точки росы" - вне зависимости от того, идет
            // ли сейчас сама продувка (если продувка временно подняла evapTemp выше точки росы - серия
            // естественно прервется, и следующая продувка потребует нового полного периода накопления).
            if (evapTemp < intakeDewPoint) {
                if (!evapBelowDewSinceMs) {
                    evapBelowDewSinceMs = now;
                }
            } else {
                evapBelowDewSinceMs = 0;
            }

            if (purgeActive) {
                if (now - purgeStartMs >= DEHUM_PURGE_DURATION_SEC * 1000) {
                    purgeActive = false;
                    // Продувка окончена - отсчет до следующей начинается заново от этого момента.
                    evapBelowDewSinceMs = now;
                    logEvent("INFO", "PURGE", "Продувка испарителя завершена");
                }
            } else if (evapBelowDewSinceMs && (now - evapBelowDewSinceMs >= DEHUM_PURGE_TRIGGER_MIN * 60000)) {
                purgeActive = true;
                purgeStartMs = now;
                logEvent("INFO", "PURGE", "Испаритель непрерывно ниже точки росы " + DEHUM_PURGE_TRIGGER_MIN + " мин - продувка " + DEHUM_PURGE_FAN_SPEED + "% на " + DEHUM_PURGE_DURATION_SEC + " сек");
            }
        } else {
            purgeActive = false;
            evapBelowDewSinceMs = 0;
        }

        if (!intakeValid) {
            // Без точки росы обратки поиск не на что опереть - скорость вентилятора не меняем.
        } else if (dehumActive && !purgeActive) {
            var dehumEvapUpper = Math.max(DEHUM_EVAP_MIN_TEMP, intakeDewPoint - DEHUM_DEW_MARGIN);
            if (evapTemp < DEHUM_EVAP_MIN_TEMP) {
                evapFanSpeed = clamp(evapFanSpeed + EVAP_FAN_STEP, EVAP_FAN_MIN, 100);
            } else if (evapTemp > dehumEvapUpper) {
                evapFanSpeed = clamp(evapFanSpeed - EVAP_FAN_STEP, EVAP_FAN_MIN, 100);
            } // иначе испаритель уже в целевой полосе - скорость не меняем
        } else if (coolingOnlyActive && supplyValid) {
            if (supplyTemp < intakeDewPoint + COOL_SUPPLY_MIN_MARGIN) {
                evapFanSpeed = clamp(evapFanSpeed + EVAP_FAN_STEP, COOL_FAN_MIN, 100);
            } else if (supplyTemp > intakeDewPoint + COOL_SUPPLY_MIN_MARGIN + COOL_SUPPLY_BAND) {
                evapFanSpeed = clamp(evapFanSpeed - EVAP_FAN_STEP, COOL_FAN_MIN, 100);
            } // иначе приток уже в целевой полосе - скорость не меняем
        }

        // ===== Авария по недостатку холодопроизводительности - см. комментарий у REFRIGERANT_FAULT_*
        // выше. Пересчитываем целевую полосу заново (а не берем dehumEvapUpper из блока поиска выше) -
        // та переменная не обновляется в цикле продувки, а недостаток холода актуален независимо от нее.
        var refrigerantFaultCondition = dehumActive && intakeValid &&
            (evapFanSpeed <= EVAP_FAN_MIN + REFRIGERANT_FAULT_FAN_MARGIN) &&
            (evapTemp > Math.max(DEHUM_EVAP_MIN_TEMP, intakeDewPoint - DEHUM_DEW_MARGIN));
        if (refrigerantFaultCondition) {
            if (!refrigerantFaultStuckSinceMs) {
                refrigerantFaultStuckSinceMs = now;
            }
        } else {
            refrigerantFaultStuckSinceMs = 0;
        }
        var refrigerantFault = !!refrigerantFaultStuckSinceMs &&
            (now - refrigerantFaultStuckSinceMs >= REFRIGERANT_FAULT_MIN * 60000);
        ctrl["RefrigerantFault"] = refrigerantFault;

        // ===== Авария "ККБ включен, а холода нет" - см. комментарий у NO_COOLING_* выше. =====
        if (valveState && evapValid && evapTemp >= NO_COOLING_EVAP_TEMP) {
            if (!noCoolingSinceMs) {
                noCoolingSinceMs = now;
            }
        } else {
            noCoolingSinceMs = 0;
        }
        var noCoolingFault = !!noCoolingSinceMs && (now - noCoolingSinceMs >= NO_COOLING_MIN * 60000);
        ctrl["NoCoolingFault"] = noCoolingFault;

        // Зуммер аварии - короткий бип раз в цикл (а не прерывистый тон, как у протечки), и только если
        // протечка сейчас не занимает зуммер - протечка приоритетнее (уже отработала выше по коду).
        if (refrigerantFault && !leakDetected) {
            if (buzzer) {
                buzzer["frequency"] = REFRIGERANT_FAULT_BUZZER_FREQUENCY;
                buzzer["volume"] = REFRIGERANT_FAULT_BUZZER_VOLUME;
                buzzer["enabled"] = true;
            }
            setTimeout(function () {
                var b = dev[BUZZER];
                if (b) b["enabled"] = false;
            }, REFRIGERANT_FAULT_BEEP_ON_MS);
        }

        // ===== Увлажнитель: отдельный режим - клапан увлажнения открыт, внешняя вода поступает в
        // поддон испарителя, влажный воздух разносится по помещению вентилятором на МАКСИМАЛЬНОЙ
        // скорости (максимальный обдув поддона - максимальное испарение), вытяжка выключена (не
        // выгонять только что добавленную влагу наружу). Состояние берется из компаратора влажности.
        var humidifyDesired = (humidityMode === "УВЛАЖНЕНИЕ");
        // Не увлажнять, если испаритель холоднее нуля - увлажнение это капиллярный соленоидный клапан,
        // подающий воду в поддон испарителя (тот же поддон, что в норме отводит конденсат); на холодном
        // испарителе вода не испаряется в поток (эффекта нет), а просто намерзает. Защита оборудования,
        // оставлена даже в базовом минимуме.
        if (evapTemp <= 0) {
            humidifyDesired = false;
        }
        humidifyState = humidifyDesired;

        var fanOn = compressorState || heatingOn || humidifyState;
        // Пока ККБ работает ради охлаждения/осушения (даже во время паузы на пуск, пока клапан еще
        // закрыт - см. compressorStartupPending выше) - скорость вентилятора считает пошаговый поиск
        // выше (evapFanSpeed, во время паузы просто держит последнее значение, не подстраивая - поиск
        // сам гейтится через dehumActive/coolingOnlyActive по valveState), кроме периодической продувки -
        // тогда фиксированная DEHUM_PURGE_FAN_SPEED. При увлажнении - всегда максимум. При обогреве -
        // фиксированная HEATING_FAN_SPEED. Ручного управления вентилятором нет.
        var compressorForEvap = compressorState && (thermalMode === "ОСУШЕНИЕ" || thermalMode === "ОХЛАЖДЕНИЕ");
        if (compressorState && thermalMode === "ОХЛАЖДЕНИЕ") {
            evapFanSpeed = Math.max(evapFanSpeed, COOL_FAN_MIN);
        }
        var fanSpeed = purgeActive ? DEHUM_PURGE_FAN_SPEED : (compressorForEvap ? evapFanSpeed : (humidifyState ? 100 : (heatingOn ? HEATING_FAN_SPEED : 0)));

        // ===== Вытяжка: полностью автоматическая, без ручного управления. Качество воздуха (CO2/VOC) -
        // приоритетное, но НЕ исключительное условие: включает вытяжку независимо от текущего режима
        // (даже поверх "всегда выключена" при увлажнении/осушении - свежий воздух важнее), но не
        // отменяет остальные правила, когда воздух в норме. Дальше - по режиму: и в осушении, и в
        // увлажнении вытяжка полностью заблокирована - оба процесса гонят обработанный
        // (осушенный/увлажненный) воздух в помещение тем же притоком, и вытяжка, забирая часть этого
        // потока наружу, не дает помещению ощутить эффект. В охлаждении и обогреве - по гистерезису
        // влажности помещения: включается выше уставка+гистерезис, выключается только когда влажность
        // вернулась к самой уставке (не уставка+гистерезис - иначе выключилась бы раньше, чем реально
        // помогла). В простое, если воздух в норме, вытяжка не нужна. airQualityBad уже посчитан выше
        // (независимо от SystemEnabled), здесь используется тот же.
        if (exhaustHumidityLatch) {
            exhaustHumidityLatch = (roomHum > targetHum);
        } else {
            exhaustHumidityLatch = (roomHum > targetHum + humHyst);
        }
        var exhaustDesired;
        if (airQualityBad) {
            exhaustDesired = true;
        } else if (refrigerantFault) {
            // Осушение объявлено, но фактически не работает (см. блок аварии выше) - обычная блокировка
            // вытяжки на время осушения тут только вредит, отвод хоть части влажного воздуха наружу лучше
            // полного бездействия.
            exhaustDesired = true;
        } else if (purgeActive) {
            // Приоритетнее обычного порога осушения, но не приоритетнее качества воздуха - весь всплеск
            // влажности от продувки должен идти в помещение, а не наружу.
            exhaustDesired = false;
        } else if (thermalMode === "ОСУШЕНИЕ") {
            exhaustDesired = false;
        } else if (humidifyState) {
            exhaustDesired = false;
        } else if (thermalMode === "ОХЛАЖДЕНИЕ" || thermalMode === "ОБОГРЕВ") {
            exhaustDesired = exhaustHumidityLatch;
        } else {
            exhaustDesired = false;
        }

        // Запоминаем для достоверности обратки в effectiveRoomTemp СЛЕДУЮЩЕГО цикла (см. выше).
        fanWasOnLastCycle = fanOn;

        try {
            if (relay10A) {
                relay10A["K2"] = !!humidifyState && !!fanOn; // клапан увлажнения - только при работающем вентиляторе
                relay10A["K3"] = !!valveState;                // клапан охлаждения - см. защиту пуска выше
                relay10A["K4"] = !!fanOn;                      // пуск вентилятора
            }
            if (relay20A) {
                relay20A["K1"] = !!compressorState;   // наружный блок (ККБ)
                relay20A["K2"] = !!heatingOn || !!dehumReheatLatch; // нагреватель - обогрев помещения или реген при осушении
                relay20A["K3"] = exhaustDesired;    // вытяжка - автоматика по режиму, см. блок выше
            }
            if (vent_p) {
                vent_p["Channel 1 Dimming Level"] = clamp(fanSpeed, 0, 100);
            }
        } catch (err) {
            logEvent("ERROR", "IO", "Ошибка записи в оборудование: " + err.message);
        }

        // CoolingActive/HeatingActive/Dehumidifying/IdleActive взаимоисключающие - зеркалят thermalMode
        // напрямую (монополия). Сырое состояние реле видно отдельно в OutdoorUnit/ValveRelay ниже.
        // IdleActive дает панелям/дашбордам возможность подсвечивать "ОЖИДАНИЕ" тем же способом, что и
        // три других состояния, без отдельной логики.
        ctrl["CoolingActive"] = (thermalMode === "ОХЛАЖДЕНИЕ");
        ctrl["HeatingActive"] = !!heatingOn;
        ctrl["Humidifying"] = !!humidifyState;
        ctrl["Dehumidifying"] = (thermalMode === "ОСУШЕНИЕ");
        ctrl["IdleActive"] = (thermalMode === "ОЖИДАНИЕ");
        ctrl["PurgeActive"] = !!purgeActive;
        ctrl["FreezeProtect"] = !!freezeProtect;
        ctrl["Fan010"] = fanSpeed;
        ctrl["Crankcase"] = !!(relay10A && relay10A["K1"]);
        ctrl["OutdoorUnit"] = !!(relay20A && relay20A["K1"]);
        ctrl["ValveRelay"] = !!(relay10A && relay10A["K3"]);
        ctrl["HeaterRelay"] = !!(relay20A && relay20A["K2"]);
        ctrl["NozzlesRelay"] = !!(relay10A && relay10A["K2"]);
        ctrl["FanRelay"] = !!(relay10A && relay10A["K4"]);
        ctrl["ExhaustRelay"] = !!(relay20A && relay20A["K3"]);

        // В статусе показываем стадию пуска контура вместо thermalMode, пока клапан еще не открылся -
        // иначе UI показывал бы "ОХЛАЖДЕНИЕ"/"ОСУШЕНИЕ" в те секунды, когда реально ничего не охлаждается
        // (ККБ либо еще не запущен, либо запущен, но клапан еще закрыт на время стабилизации).
        var thermalModeDisplay = thermalMode;
        if (compressorWaitingForCrankcase) {
            thermalModeDisplay = "ПРОГРЕВ КАРТЕРА";
        } else if (compressorStartupPending) {
            thermalModeDisplay = "ЗАПУСК ККБ";
        }

        ctrl["Status"] = (roomValid ? (effectiveRoomTemp.toFixed(2) + "°C | " + roomHum.toFixed(0) + "% | ") : "НЕТ ДАННЫХ ПОГРЕБА | ") + thermalModeDisplay +
            (humidifyState ? " | УВЛАЖНЕНИЕ" : "") +
            (purgeActive ? " | ПРОДУВКА" : "") +
            (freezeProtect ? " | ЗАЩИТА ОТ ЗАМОРОЗКИ" : "") +
            (refrigerantFault ? " | АВАРИЯ ХОЛОДА" : "") +
            (noCoolingFault ? " | НЕТ ХОЛОДА" : "") +
            (sensorFault ? " | НЕТ ДАННЫХ ДАТЧИКОВ" : "");
    } catch (err) {
        logEvent("ERROR", "CTRL", "Ошибка цикла: " + err.message);
        if (dev[CTRL_ID]) dev[CTRL_ID]["Status"] = "ОШИБКА: " + err.message;
    }
}

setInterval(controlLoop, CONTROL_INTERVAL);
