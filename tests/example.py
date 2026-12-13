"""Назначения устройств погреба, на котором проект вырос: общий пример для тестов."""

MAPPING = {
    "room_temp": "wb-msw-v4_50/Temperature", "room_hum": "wb-msw-v4_50/Humidity", "room_dew": "wb-msw-v4_50/Dew Point",
    "room_co2": "wb-msw-v4_50/CO2", "room_voc": "wb-msw-v4_50/Air Quality (VOC)", "room_sound": "wb-msw-v4_50/Sound Level",
    "room_illuminance": "wb-msw-v4_50/Illuminance", "room_motion": "wb-msw-v4_50/Current Motion",
    "evap_temp": "wb-mai6_2/IN 3 Temperature", "condenser_temp": "wb-mai6_2/IN 1 P Temperature",
    "supply_temp": "HTE.Vx-RS485_1/air_temperature", "supply_hum": "HTE.Vx-RS485_1/relative_humidity",
    "supply_dew": "HTE.Vx-RS485_1/dew_point_temperature",
    "intake_temp": "HTE.Vx-RS485_2/air_temperature", "intake_hum": "HTE.Vx-RS485_2/relative_humidity",
    "intake_dew": "HTE.Vx-RS485_2/dew_point_temperature",
    "crankcase_temp": "", "outdoor_temp": "",
    "leak_input": "wb-gpio/W1_IN",
    "compressor": "wb-mr3_230/K1", "heater": "wb-mr3_230/K2", "exhaust": "wb-mr3_230/K3",
    "crankcase": "wb-mr6cu_13/K1", "nozzles": "wb-mr6cu_13/K2", "valve": "wb-mr6cu_13/K3", "fan_relay": "wb-mr6cu_13/K4",
    "fan_speed": "wb-mao4_9/Channel 1 Dimming Level",
    "buzzer": "buzzer", "ups": "auto",
}
