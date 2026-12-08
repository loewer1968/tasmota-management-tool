"""Tasmota backup value formatting and device/GPIO interpretation."""

import json


def flatten(value, prefix=""):
    rows = []
    if isinstance(value, dict):
        for key, child in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            rows.extend(flatten(child, name))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            rows.extend(flatten(child, f"{prefix}[{index}]"))
        if not value:
            rows.append((prefix, "[]"))
    else:
        rows.append((prefix, json.dumps(value, ensure_ascii=False) if value is None else str(value)))
    return rows


# Common Tasmota GPIO function IDs (Tasmota component table). Unknown IDs remain
# visible as numeric codes instead of being guessed.
GPIO_FUNCTIONS = {
    32: "Button", 64: "Button_n", 96: "Button_i", 128: "Button_in",
    160: "Switch", 192: "Switch_n", 224: "Relay", 256: "Relay_i",
    288: "Led", 320: "Led_i", 352: "Counter", 384: "Counter_n",
    416: "PWM", 448: "PWM_i", 480: "Buzzer", 512: "Buzzer_i",
    544: "LedLink", 576: "LedLink_i", 608: "I2C SCL", 640: "I2C SDA",
    672: "SPI MISO", 704: "SPI MOSI", 736: "SPI CLK", 768: "SPI CS",
    800: "SPI DC", 832: "SSPI MISO", 864: "SSPI MOSI", 896: "SSPI SCLK",
    928: "SSPI CS", 960: "SSPI DC", 992: "Backlight", 1024: "Display Reset",
    1056: "IRsend", 1088: "IRrecv", 1120: "RFSend", 1152: "RFrecv",
    1184: "DHT11", 1216: "AM2301/DHT22", 1248: "SI7021", 1312: "DS18x20",
    1376: "WS2812", 1408: "MH-Z19 Tx", 1440: "MH-Z19 Rx",
    1472: "PZEM Tx", 1504: "PZEM004 Rx", 1536: "PZEM016 Rx", 1568: "PZEM017 Rx",
    1600: "SenseAir Tx", 1632: "SenseAir Rx", 1664: "PMS5003 Tx", 1696: "PMS5003 Rx",
    1728: "SDS011 Tx", 1760: "SDS011 Rx", 1792: "Serial Bridge Tx", 1824: "Serial Bridge Rx",
    1856: "SR04 Trigger", 1888: "SR04 Echo", 1920: "SDM120 Tx", 1952: "SDM120 Rx",
    1984: "SDM630 Tx", 2016: "SDM630 Rx", 2048: "TM1638 CLK", 2080: "TM1638 DIO",
    2112: "TM1638 STB", 2176: "HX711 SCK", 2208: "HX711 DAT",
    2272: "Tuya Tx", 2304: "Tuya Rx", 2592: "HLW/BL SEL", 2624: "HLW/BL SEL_i",
    2656: "HLW/BL CF1", 2688: "HLW8012 CF", 2720: "BL0937 CF",
    3072: "CSE7766 Tx", 3104: "CSE7766 Rx", 3200: "Serial Tx", 3232: "Serial Rx",
    4704: "ADC Input", 4736: "ADC Temperature", 4768: "ADC Light", 4800: "ADC Button",
}

ESP8266_GPIO_ORDER = [0, 1, 2, 3, 4, 5, 9, 10, 12, 13, 14, 15, 16, 17]
ESP32_GPIO_ORDER = [0, 1, 2, 3, 4, 5, 9, 10, 12, 13, 14, 15, 16, 17,
                    18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 6, 7, 8, 11,
                    32, 33, 34, 35, 36, 37, 38, 39]
LEGACY_GPIO_FUNCTIONS = {
    1: "DHT11", 2: "AM2301/DHT22", 3: "SI7021", 4: "DS18x20",
    5: "I2C SCL", 6: "I2C SDA", 7: "WS2812", 8: "IRsend",
    9: "Switch1", 10: "Switch2", 11: "Switch3", 12: "Switch4",
    13: "Switch5", 14: "Switch6", 15: "Switch7", 16: "Switch8",
    17: "Button1", 18: "Button2", 19: "Button3", 20: "Button4",
    21: "Relay1", 22: "Relay2", 23: "Relay3", 24: "Relay4",
    25: "Relay5", 26: "Relay6", 27: "Relay7", 28: "Relay8",
    37: "PWM1", 38: "PWM2", 39: "PWM3", 40: "PWM4", 41: "PWM5",
    42: "Counter1", 43: "Counter2", 44: "Counter3", 45: "Counter4",
    51: "IRrecv", 52: "Led1", 53: "Led2", 54: "Led3", 55: "Led4",
    56: "Led1_i", 57: "Led2_i", 58: "Led3_i", 59: "Led4_i",
    60: "MH-Z19 Rx", 61: "MH-Z19 Tx", 62: "PZEM Tx", 63: "PZEM004 Rx",
    66: "SPI CS", 67: "SPI DC", 68: "Backlight", 69: "PMS5003",
    73: "SR04 Trigger", 74: "SR04 Echo", 75: "SDM120 Tx", 76: "SDM120 Rx",
    82: "Switch1_n", 83: "Switch2_n", 84: "Switch3_n", 85: "Switch4_n",
    90: "Button1_n", 91: "Button2_n", 92: "Button3_n", 93: "Button4_n",
    94: "Counter1_n", 95: "Counter2_n", 96: "Counter3_n", 97: "Counter4_n",
    130: "HLWBL SEL", 131: "HLWBL SEL_i", 132: "HLWBL CF1",
    133: "HLW8012 CF", 134: "BL0937 CF", 143: "MY92x1 DI", 144: "MY92x1 DCKI",
    145: "CSE7766 Tx", 146: "CSE7766 Rx", 148: "Serial Tx", 149: "Serial Rx",
    255: "User",
}


def gpio_function(code, legacy=False):
    try:
        code = int(code)
    except (TypeError, ValueError):
        return str(code)
    if code == 0:
        return "Nicht belegt (None)"
    if code == 65504:
        return "Vom Modul übernommener/frei konfigurierbarer Pin"
    if legacy:
        return f"{LEGACY_GPIO_FUNCTIONS[code]} (Legacy-Code {code})" if code in LEGACY_GPIO_FUNCTIONS else f"Unbekannte Legacy-Funktion (Code {code})"
    if code == 1:
        return "Frei konfigurierbar (User)"
    base = (code // 32) * 32
    function = GPIO_FUNCTIONS.get(base)
    if function:
        channel = code - base + 1
        # Most Tasmota functions use consecutive codes for channel numbers.
        return f"{function}{channel} (Code {code})"
    return f"Unbekannte Funktion (Code {code})"


def format_firmware_version(value):
    """Render Tasmota's packed hex version (e.g. 0x0e020000) as 14.2.0."""
    if isinstance(value, str):
        try:
            number = int(value, 0)
        except ValueError:
            return value
    elif isinstance(value, int):
        number = value
    else:
        return str(value)
    if number > 0xFFFF:
        major = (number >> 24) & 0xFF
        minor = (number >> 16) & 0xFF
        patch = (number >> 8) & 0xFF
        build = number & 0xFF
        return f"{major}.{minor}.{patch}" + (f".{build}" if build else "")
    return str(value)


def device_network_details(status):
    """Extract Tasmota interface addresses and derive the ESP chip ID."""
    if not isinstance(status, dict):
        raise ValueError("Tasmota lieferte keine gültige Status-Antwort.")
    network = status.get("StatusNET")
    if not isinstance(network, dict):
        raise ValueError("Status-Antwort enthält keine StatusNET-Daten.")

    def format_mac(value, label, required=False):
        if value in (None, ""):
            if required:
                raise ValueError(f"{label} fehlt in der Status-Antwort.")
            return "—"
        if not isinstance(value, str):
            raise ValueError(f"{label} hat ein ungültiges Format.")
        octets = value.replace("-", ":").split(":")
        if len(octets) != 6 or any(
                len(octet) != 2 or any(char not in "0123456789ABCDEF" for char in octet.upper())
                for octet in octets):
            raise ValueError(f"{label} hat ein ungültiges MAC-Adressformat.")
        return ":".join(octet.upper() for octet in octets)

    def format_ip(value):
        if value in (None, "", "0.0.0.0"):
            return "—"
        return str(value)

    wlan_mac = format_mac(network.get("Mac"), "WLAN-MAC", required=True)
    ethernet = network.get("Ethernet")
    if ethernet is not None and not isinstance(ethernet, dict):
        raise ValueError("Ethernet-Daten in der Status-Antwort sind ungültig.")
    ethernet = ethernet or {}
    chip_id = "".join(wlan_mac.split(":")[-3:])
    return {
        "esp_chip_id": chip_id,
        "wlan_mac": wlan_mac,
        "ethernet_mac": format_mac(ethernet.get("Mac"), "Ethernet-MAC"),
        "wlan_ip": format_ip(network.get("IPAddress")),
        "ethernet_ip": format_ip(ethernet.get("IPAddress")),
    }


def device_details(data):
    if not isinstance(data, dict):
        return "Geräteinformationen nicht verfügbar", []
    def first(*keys):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list) and value:
                value = value[0]
            if value not in (None, "", [], {}):
                return value
        return None

    template = data.get("user_template") or data.get("template") or {}
    if isinstance(template, str):
        try:
            template = json.loads(template)
        except (TypeError, ValueError):
            template = {"NAME": template}
    if not isinstance(template, dict):
        template = {}
    name = first("friendlyname", "device_name", "hostname", "mqtt_topic")
    module = first("module")
    template_name = template.get("NAME") or template.get("name")
    model = template_name or first("module_name", "module")
    firmware = first("version", "build")
    lines = [f"Gerät: {name or 'nicht angegeben'}",
             f"Modul/Modell: {model if model is not None else 'nicht angegeben'}"]
    if module is not None and (model is None or str(module) != str(model)):
        lines.append(f"Modul-ID: {module}")
    if firmware is not None:
        lines.append(f"Firmware: {format_firmware_version(firmware)}")

    gpio = data.get("my_gp")
    legacy_gpio = isinstance(gpio, list)
    if gpio is None:
        gpio = data.get("gpio")
    if gpio is None and template:
        gpio = template.get("GPIO") or template.get("gpio")
    if isinstance(gpio, dict):
        try:
            pins = sorted(((int(pin.replace("GPIO", "")), value) for pin, value in gpio.items()), key=lambda x: x[0])
            gpio = [value for _, value in pins]
            order = [pin for pin, _ in pins]
        except (TypeError, ValueError):
            order = []
    else:
        order = []
    pin_rows = []
    if isinstance(gpio, list):
        if not order:
            if legacy_gpio:
                order = list(range(len(gpio)))
            else:
                order = ESP32_GPIO_ORDER if len(gpio) >= 36 else ESP8266_GPIO_ORDER
        for index, code in enumerate(gpio):
            try:
                legacy_code = legacy_gpio and int(code) <= 255
            except (TypeError, ValueError):
                legacy_code = legacy_gpio
            if index < len(order):
                pin = order[index]
                pin_rows.append((f"GPIO{pin}", gpio_function(code, legacy=legacy_code), str(code)))
            else:
                pin_rows.append((f"GPIO-Index {index}", gpio_function(code, legacy=legacy_code), str(code)))
    if "gpio16" in data and not (isinstance(gpio, list) and len(gpio) == 14):
        pin_rows.append(("GPIO16", gpio_function(data["gpio16"]), str(data["gpio16"])))
    return "   |   ".join(lines), pin_rows
