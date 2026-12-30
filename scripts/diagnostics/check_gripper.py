#!/usr/bin/env python3
import argparse
import time

GRIP_CHANNEL = 15
GRIP_SAFE_MIN = 80
GRIP_SAFE_MAX = 145
GRIP_MID = 112


def main():
    parser = argparse.ArgumentParser(
        description="Manuálny diagnostický test grippera (bezpečný rozsah 80°–145°)."
    )
    parser.add_argument(
        "--actuate",
        action="store_true",
        help="Povinný príznak pre fyzický pohyb serva (bez neho nič nevykoná).",
    )
    args = parser.parse_args()

    if not args.actuate:
        print(
            f"Bezpečný režim: na fyzický test kanálu {GRIP_CHANNEL} "
            f"({GRIP_SAFE_MIN}°–{GRIP_SAFE_MAX}°) spusti s príznakom --actuate."
        )
        return

    from adafruit_servokit import ServoKit

    print("Inicializujem PCA9685...")
    kit = ServoKit(channels=16)
    kit.servo[GRIP_CHANNEL].set_pulse_width_range(500, 2500)

    print(f"Presúvam servo na stred ({GRIP_MID} stupňov)...")
    kit.servo[GRIP_CHANNEL].angle = GRIP_MID
    time.sleep(1)

    print(f"Skok na {GRIP_SAFE_MIN} stupňov (otvorené)...")
    kit.servo[GRIP_CHANNEL].angle = GRIP_SAFE_MIN
    time.sleep(1)

    print(f"Skok na {GRIP_SAFE_MAX} stupňov (zatvorené)...")
    kit.servo[GRIP_CHANNEL].angle = GRIP_SAFE_MAX
    time.sleep(1)

    print(f"Späť na stred ({GRIP_MID} stupňov)...")
    kit.servo[GRIP_CHANNEL].angle = GRIP_MID
    time.sleep(1)

    print(f"\nTeraz test plynulého pohybu (od {GRIP_SAFE_MIN} do {GRIP_SAFE_MAX} s krokom 5)...")
    for angle in range(GRIP_SAFE_MIN, GRIP_SAFE_MAX + 1, 5):
        kit.servo[GRIP_CHANNEL].angle = angle
        time.sleep(0.05)

    print("Hotovo. Uvoľňujem servo.")
    kit.servo[GRIP_CHANNEL].angle = None


if __name__ == "__main__":
    main()
