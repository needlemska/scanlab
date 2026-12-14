"""Полный проход сканера на телефоне без единого касания экрана.

С Windows нажать на экран iPhone нечем: DVT умеет запускать приложение, снимать
скриншот и читать логи, но тапов не передаёт. Поэтому приложение умеет автопилот
(см. `MeshScanView.runAutoPilot`): запускается с `SCANLAB_AUTO=<секунды>`, само
начинает скан, через N секунд останавливается, при желании калибруется эталоном
в кадре, экспортирует папку `lidar-…` и пишет `Documents/Scans/autopilot-latest.txt`.

Этот скрипт: запускает приложение с нужными переменными, ждёт свежий отчёт,
забирает его по USB и печатает результат.

Коды возврата: 0 — скан и экспорт прошли, 2 — автопилот отработал с ошибкой,
3 — свежего отчёта нет.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys
import tempfile
import time

DEFAULT_UDID = "00008130-000A44C01443001C"
DEFAULT_BUNDLE = "com.scanlab.app.3CB3DRNXR2"
REPORT_REMOTE = "Documents/Scans/autopilot-latest.txt"


def run(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pymobiledevice3"] + args,
        capture_output=True,
        timeout=timeout,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def launch(udid: str, bundle: str, seconds: float, reference: str | None,
           grab: bool = False) -> str:
    # Если приложение уже работает, DVT вернёт старый pid и НЕ применит новые
    # переменные окружения — автопилот молча не стартует (поймано 14.12.2026).
    run(["developer", "dvt", "pkill", "ScanLab", "--udid", udid])
    time.sleep(1)
    args = [
        "developer", "dvt", "launch", bundle, "--udid", udid,
        "--env", "SCANLAB_TAB=0",
        "--env", f"SCANLAB_AUTO={seconds:g}",
    ]
    if reference:
        args += ["--env", f"SCANLAB_AUTO_REF={reference}"]
    if grab:
        # Кадр камеры: AR-слой не попадает в DVT-скриншот, без него не видно сцену.
        args += ["--env", "SCANLAB_GRAB=1"]
    # После pkill первый DVT-запуск иногда падает транзиентно (14.12.2026):
    # «Trying again over a no-root userspace tunnel» и код возврата != 0.
    text = ""
    for attempt in range(3):
        res = run(args)
        text = (res.stdout or "") + (res.stderr or "")
        if "launched" in text.lower() or res.returncode == 0:
            return text.strip()
        if attempt < 2:
            time.sleep(2 + attempt)
    tail = " | ".join(line.strip() for line in text.splitlines() if line.strip())[-400:]
    raise RuntimeError(f"launch failed after 3 attempts: {tail}")


def pull_report(udid: str, bundle: str) -> dict | None:
    """Скопировать отчёт в temp и вернуть разобранный JSON (или None)."""
    target = pathlib.Path(tempfile.mkdtemp(prefix="scanlab-auto-")) / "autopilot.txt"
    run(["apps", "pull", bundle, REPORT_REMOTE, str(target), "--udid", udid])
    if not target.exists() or target.stat().st_size == 0:
        return None
    text = target.read_text(encoding="utf-8", errors="replace").strip()
    if not text.startswith("{"):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def report_time(report: dict) -> dt.datetime | None:
    """Время отчёта как aware-datetime.

    Python 3.10 не понимает суффикс «Z» в `fromisoformat`, а приложение пишет
    именно его. Раньше это давало None, и НЕразобранное время считалось свежим —
    скрипт принимал отчёт недельной давности за новый результат.
    """
    raw = report.get("time")
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(dt.timezone.utc)


def mm(meters: float) -> str:
    return f"{meters * 1000:.1f}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Просканировать объект автопилотом и забрать отчёт")
    parser.add_argument("--udid", default=DEFAULT_UDID)
    parser.add_argument("--bundle", default=DEFAULT_BUNDLE)
    parser.add_argument("--seconds", type=float, default=25.0, help="сколько секунд сканировать")
    parser.add_argument("--reference", default=None, choices=["a4", "card", "coin"],
                        help="эталон в кадре для автокалибровки (необязательно)")
    parser.add_argument("--timeout", type=int, default=None, help="сколько ждать отчёт, с")
    parser.add_argument("--grab", action="store_true",
                        help="сохранить кадр камеры и забрать его (SCANLAB_GRAB)")
    parser.add_argument("--out", default=".scratch", help="куда сложить кадр")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    timeout = args.timeout if args.timeout is not None else int(args.seconds) + 180
    started = dt.datetime.now().astimezone()
    print(f"[autopilot] запускаю {args.bundle}: скан {args.seconds:g} c"
          + (f", эталон {args.reference}" if args.reference else ", без калибровки"))
    print("  " + launch(args.udid, args.bundle, args.seconds, args.reference, args.grab))

    deadline = time.time() + timeout
    report = None
    while time.time() < deadline:
        time.sleep(5)
        report = pull_report(args.udid, args.bundle)
        if report is None:
            print("  отчёта ещё нет, ждём")
            continue
        stamp = report_time(report)
        if stamp is None:
            print("  в отчёте нет разборчивого времени — считаем старым, ждём новый")
            report = None
            continue
        if stamp >= started - dt.timedelta(minutes=2):
            break
        print(f"  отчёт старый ({stamp.isoformat()}), ждём новый")
        report = None

    if report is None:
        print("[autopilot] свежего отчёта нет: приложение не запустилось или не пишет файл")
        return 3

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"  время: {report.get('time')} → {report.get('finishedAt')}")
        print(f"  скан: {report.get('scanSeconds')} c, экспорт: {report.get('exportSeconds')} c")
        print(f"  якорей {report.get('anchors')}, вершин {report.get('vertices')}, "
              f"треугольников {report.get('triangles')}")
        size = report.get("sizeMeters") or [0, 0, 0]
        print(f"  габарит меша: {mm(size[0])} × {mm(size[1])} × {mm(size[2])} мм")
        smart = report.get("smartMeters")
        if smart:
            print(f"  умный габарит: {mm(smart[0])} × {mm(smart[1])} × {mm(smart[2])} мм "
                  f"({report.get('smartMethod') or '—'})")
        elif report.get("smartHint"):
            print(f"  умный габарит: нет — {report['smartHint']}")
        else:
            print(f"  умный габарит: нет ({report.get('status')})")
        factor = report.get("calibrationFactor")
        if report.get("reference"):
            print(f"  калибровка по эталону {report['reference']}: поправка ×{factor}")
        else:
            print(f"  калибровка: без эталона, поправка ×{factor}")
        if report.get("archive"):
            print(f"  архив: {report['archive']}")
        if report.get("grab"):
            local = pathlib.Path(args.out) / str(report["grab"])
            local.parent.mkdir(parents=True, exist_ok=True)
            run(["apps", "pull", args.bundle, "Documents/Scans/" + str(report["grab"]),
                 str(local), "--udid", args.udid])
            if local.exists():
                print(f"  кадр камеры: {local} ({local.stat().st_size} байт)")
            else:
                print(f"  кадр камеры: {report['grab']} — вытащить не удалось")
        if report.get("error"):
            print(f"  ошибка: {report['error']}")
        print(f"[autopilot] результат: {report.get('result')}")

    return 0 if report.get("result") == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
