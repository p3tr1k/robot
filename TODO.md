# TODO – Plánované vylepšenia robota

Tento súbor slúži ako zoznam budúcich úloh a hardvérových rozšírení pre človeka aj AI agenta.

## 1. Predný 3D držiak: Ultrazvuk (HY-SRF05) + 3,5" SPI displej (XPT2046)
- [ ] Navrhnúť a vytlačiť predný držiak (montáž na 2 predné otvory) tak, aby rameno pri pohybe nekolidovalo s displejom ani senzorom.
- [ ] Namontovať **HY-SRF05** vodorovne pod displej (pin `OUT` nezapájať, na `ECHO` použiť odporový delič `1 kΩ + 2 kΩ` z 5 V na 3,3 V).
- [ ] Pripojiť 3,5" displej káblikmi (namiesto priameho nasunutia na celú 40-pinovú lištu) a vyriešiť kolíziu `GPIO 24` s ľavým motorom (`motors.py`).
- [ ] Rozbehať zobrazenie na displeji:
  - minimalistické oči/tvár podľa stavu robota (počúva, premýšľa, prekážka, OK),
  - stavové info (IP adresa, režim `MANUAL`/`AUTO`, vzdialenosť z ultrazvuku),
  - dotykové tlačidlá (`AUTO/MANUAL`, `PARK`, `SHUTDOWN` – náhrada za odstránený `off_button`),
  - funkcia **svietidla** (`light_on` / `light_off` – maximálny biely jas `#FFFFFF` na prisvietenie pre kameru v tme).

## 2. Autonómny režim (`clipspy` + Vision LLM)
- [ ] Pridať prepínanie režimov `MANUAL` / `AUTO` do `app.py` a webového rozhrania (prepnutie do `MANUAL` okamžite zastaví autonómnu slučku).
- [ ] Pridať tvrdú lokálnu bezpečnostnú brzdu podľa ultrazvuku (okamžité `stop()` pri prekážke, bez čakania na LLM).
- [ ] Integrovať expertný systém **`clipspy`** s bázou znalostí (štruktúrované fakty a pravidlá v `.clp` / JSON).
- [ ] Pri neznámej situácii (žiadne pravidlo nezaberie) poslať fotku z kamery + fakty z CLIPS do Vision LLM:
  - LLM vráti štruktúrovaný JSON zoznam akcií,
  - robot sa pokúsi postup vykonať cez `hardware_lock`,
  - ak je výsledok úspešný → zapíše novú znalosť do bázy znalostí,
  - ak neúspešný → pošle feedback + novú fotku späť LLM (s limitom pokusov proti zacykleniu).

## 3. Hlasové ovládanie a reč
- [ ] Pripojiť **USB mini mikrofón** a rozbehať prevod reči na text (`Vosk` / `faster-whisper` alebo API).
- [ ] Pripojiť **Pimoroni Speaker pHAT** cez I2S (`GPIO 18, 19, 21`) a rozbehať syntézu reči v slovenčine (`piper-tts`).
- *(Záloha: ak by USB mikrofón nestačil, dá sa použiť I2S MEMS mikrofón **Adafruit SPH0645LM4H** na `GPIO 20`.)*

## 4. Budúcnosť (voliteľné)
- [ ] Ak doslúži starý vysávač Xiaomi / Roborock S5/S50, zvážiť recykláciu jeho **LDS LiDAR** vežičky cez UART pre 360° mapovanie v novom prostredí.
