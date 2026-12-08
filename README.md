# Waspmote Smart Room Gateway

An end-to-end IoT prototype for smart-room occupancy detection and simulated energy management, built with **Libelium Waspmote** sensor nodes communicating over **IEEE 802.15.4 (XBee)** and a **Python** desktop monitoring gateway.

## System Architecture

1. **Sensor Node (`firmware/smart_room_node.pde`)**
   - Reads room occupancy via a PIR motion sensor connected to `SOCKET_1` on the Waspmote Events Board v3.0.
   - Controls simulated room loads (light and air conditioning) via onboard LEDs (`LED0`, `LED1`) based on occupancy state.
   - Formats sensor readings, actuator states, and battery percentage into ASCII frames and transmits them over XBee 802.15.4 (`PAN ID: 0x1234`, `Channel: 0x0C`).

2. **Desktop Gateway (`gateway/gateway_gui.py`)**
   - Multi-threaded serial receiver built with `digi-xbee` and `Tkinter` (`ttk` dark theme) to prevent UI blocking during packet acquisition.
   - **Smart Room Live Dashboard:** Real-time room cards displaying PIR status, light/AC state, battery level alerts, toast notifications on state transitions, and estimated power/energy KPIs (`W`, `Wh`, eco-saving %).
   - **Live Sensor Charts:** Embedded `Matplotlib` step and time-series plots tracking battery discharge and sensor/actuator states over time.
   - **Packet Inspector & Export:** Raw ASCII frame table, event log, and one-click CSV data export.

## Getting Started

### Prerequisites
- Python 3.10+
- Libelium Waspmote IDE (to flash the sensor node)
- XBee 802.15.4 USB coordinator connected to the host PC

### Installation & Run
```bash
git clone [https://github.com/mariaapiina/waspmote-smart-room-gateway.git](https://github.com/mariaapiina/waspmote-smart-room-gateway.git)
cd waspmote-smart-room-gateway
pip install -r requirements.txt
python gateway/gateway_gui.py
```bash

Configure the serial COM port, baud rate (115200), PAN ID (1234), and channel (0C) from the top bar, then click Avvia Ricezione.

### 3. Rifiniture finali sul repository
* **Pin:** Clicca sul tasto **Pin** in alto a destra nella pagina del repository così comparirà subito in evidenza nella tua home di GitHub[cite: 18].
* **Topics (Tag):** Clicca sull'ingranaggio accanto ad **About** (a destra) e aggiungi 4-5 tag pertinenti come `iot`, `python`, `waspmote`, `xbee`, `tkinter`, `embedded-systems`[cite: 18].
