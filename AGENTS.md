# Pravidlá projektu (AGENTS.md)

Tento súbor definuje záväzné pravidlá pre prácu človeka aj všetkých AI agentov a subagentov v projekte `butter-robot`.

## 1. Zdroj pravdy a workflow (`ThinkPad -> GitHub -> RPi`)
- **Jediný zdroj pravdy je GitHub (`origin/main` na `p3tr1k/robot`).**
- Všetky úpravy kódu, testy (`make test` / `uv run pytest`) a git commity sa robia **výhradne na ThinkPade**.
- Po pushi na GitHub sa kód nasadzuje na Raspberry Pi cez `make deploy` (`scripts/deploy.sh`), ktorý:
  1. spustí lokálne `pytest` testy,
  2. overí čistý git stav a pushne `main` na `origin`,
  3. cez SSH na RPi vykoná `git pull --ff-only origin main`,
  4. aktualizuje `.venv` pri zachovaní `include-system-site-packages = true` (kvôli systémovým apt balíkom `picamera2`, `cv2`, `gpiozero`, `lgpio`, `spidev`),
  5. reštartuje `robot-web.service` a overí read-only healthchecky (`/distance`, `/faces/status`).
- **Nikdy neupravuj sledované súbory priamo na Raspberry Pi.**

## 2. Architektúra subagentov
- Orchestrátor plánuje, rozdeľuje prácu a kontroluje výstupy.
- Špecializovaní subagenti robia implementáciu, review/testy a DevOps overenie v malých, samostatne otestovateľných a reverzibilných krokoch.
- Každý funkčný krok musí mať odpovedajúce unit testy v `tests/` s mockovaným hardvérom.

## 3. PRÍSNE PRAVIDLO BEZPEČNOSTI HARDVÉRU
- **Žiaden agent ani subagent NESMIE na Raspberry Pi spúšťať ostré pohybové príkazy motorov ani serv bez výslovného súhlasu používateľa v danom kroku.**
  - Zakázané bez súhlasu: `POST /command/*`, `POST /park_arm`, `POST /release_servos`, spúšťanie `scripts/diagnostics/check_gripper.py --actuate` alebo akýchkoľvek iných skriptov hýbajúcich DC motormi či PCA9685 servami.
  - Povolené počas schváleného nasadenia/diagnostiky: read-only kontroly (`/distance`, `/faces/status`, `systemctl status`, `journalctl`, import checky) a reštart `robot-web.service`.

## 4. Kalibrácia fyzických dorazov
- **Nikdy si nevymýšľaj ani nehádaj fyzické limity kĺbov** (najmä `SHOULDER` a `TILT` v blízkosti predného 3,5" displeja). Pred nasadením zmien limitov ich vždy navrhni používateľovi na schválenie alebo si vyžiadaj odmerané hodnoty.

## 5. Tajné údaje a súkromie
- **Nikdy nečítaj ani nevypisuj obsah `/home/robot/robot/.env`** (API kľúče, heslá).
- Do Gitu sa nikdy nesmú dostať `.env`, fotky v `faces/`, modely v `models/` a `piper/`, `.venv/` ani `__pycache__/`.
