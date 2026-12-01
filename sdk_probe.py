"""Read-only connection check and one spoken sentence using the official SDK."""

import cozmo


def probe(robot):
    print("Offizielles SDK verbunden. Cozmo sagt jetzt einen Testsatz.", flush=True)
    robot.say_text("Hallo, ich bin Cozmo.", use_cozmo_voice=True).wait_for_completed()
    print("SDK-Test beendet.", flush=True)


if __name__ == "__main__":
    cozmo.robot.Robot.drive_off_charger_on_connect = False
    cozmo.run_program(probe)
