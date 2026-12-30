# TODO – Plánované vylepšenia robota

Tento súbor sleduje dokončené míľniky a budúce nápady pre človeka aj AI agenta.

## Dokončené
- [x] Predný 3D držiak: montáž ultrazvuku **HY-SRF05** (odporový delič `1 kΩ + 2 kΩ` na `ECHO`) a 3,5" SPI displeja (`DC=24`, `RST=25`).
- [x] Zobrazenie na 3,5" SPI displeji: animované oči/tvár, lokálna LAN IP (30 s cache), vzdialenosť z ultrazvuku a funkcia **svietidla** (`/toggle_light`).
- [x] Ochrana predného displeja pred nárazom zápästia (`WRIST_DISPLAY_SAFE_MAX = 40°` v zóne `SHOULDER_A 30°–125°`).
- [x] Lokálna ultrazvuková brzda pre jazdu vpred (`OBSTACLE_STOP_CM = 18`, okamžité zastavenie bez čakania na LLM, `409 obstacle_ahead`).
- [x] Slovenská syntéza reči (**Piper TTS**) cez Bluetooth reproduktor s automatickým pripájaním a backoffom.
- [x] Hlasové Q&A cez I2S mikrofón **SPH0645** (`arecord`) + **Gemini API** s rozpoznávaním tvárí detí (**OpenCV YuNet + SFace**).
- [x] Refaktoring architektúry (`config.py`, `create_app()`, `start_hardware()` / `stop_hardware()`), plynulý jog loop, blokácia jazdy (`409 arm_not_parked`), prerušiteľný `park_arm()`, voliteľný `ROBOT_API_TOKEN`, unit testy s mockovaným hardvérom a bezpečný `make deploy`.

## Budúce nápady
- [ ] **Mechanické odľahčenie ramena a predprogramované pózy:** kratšia páka alebo protipružina pre lakeť `MG996R`, potom pridať pózy (`pose_rest`, `pose_ready`, `pose_wave`).
- [ ] **Audio hardvér a lokálne hlasové ovládanie:** hardvérový I2S zosilňovač `MAX98357A` do krabičky + voliteľné lokálne wake-word / STT.
- [ ] **Rozšírenie 3,5" displeja:** výrazy očí pre počúvanie/premýšľanie/rozprávanie a prípadná podpora dotykovej vrstvy `XPT2046`.
- [ ] **Autonómny režim (`MANUAL` / `AUTO`):** prepínanie režimov vo webovom UI, integrácia `clipspy` + Vision LLM a prípadný UART LDS LiDAR.
