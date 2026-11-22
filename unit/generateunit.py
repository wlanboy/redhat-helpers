#!/usr/bin/env python3
"""
generateunit.py

Erstellt interaktiv eine systemd User Unit (systemctl --user) fuer eine
Java- (JAR) oder Python-Anwendung:
  - laesst per Nummer eine mit 'search_env.py' gefundene (oder zuvor
    gespeicherte) Java-/Python-Installation waehlen, alternativ einen
    eigenen Pfad angeben (der optional fuer kuenftige Laeufe gespeichert
    wird, siehe envstore.py)
  - fragt nach der JAR-Datei bzw. dem Python-Skript
  - fragt nach zusaetzlichen Interpreter- und Programm-Parametern
  - fragt nach einer optionalen EnvironmentFile
  - baut daraus eine .service-Datei unter ~/.config/systemd/user/
  - bietet an, "systemctl --user daemon-reload" und "enable --now"
    direkt auszufuehren

Kompatibel zu Python 3.9 (kein match-Statement, keine X | Y Type-Hints).
"""

import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from envstore import add_entry, get_version, load_environments, save_environments
from helper import die, error, run_systemctl

UNIT_DIR = Path.home() / ".config" / "systemd" / "user"


def ask(prompt: str, default: str | None = None, required: bool = False) -> str:
    suffix = f" [{default}]" if default is not None else ""
    while True:
        value = input(f"{prompt}{suffix}: ").strip()
        if not value:
            if default is not None:
                return default
            if not required:
                return ""
            error("Eingabe darf nicht leer sein.")
            continue
        return value


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    hint = "J/n" if default else "j/N"
    while True:
        value = input(f"{prompt} [{hint}]: ").strip().lower()
        if not value:
            return default
        if value in ("j", "ja", "y", "yes"):
            return True
        if value in ("n", "nein", "no"):
            return False
        error("Bitte mit j oder n antworten.")


def ask_choice(prompt: str, choices: dict, default: str) -> str:
    print(prompt)
    for key, label in choices.items():
        marker = " (Standard)" if key == default else ""
        print(f"  [{key}] {label}{marker}")
    while True:
        value = input("Auswahl: ").strip() or default
        if value in choices:
            return value
        error(f"Ungueltige Auswahl '{value}'.")


def ask_existing_path(prompt: str, must_be_file: bool = True) -> Path:
    while True:
        raw = ask(prompt, required=True)
        path = Path(raw).expanduser()
        if must_be_file and not path.is_file():
            error(f"Datei '{path}' existiert nicht.")
            continue
        if not must_be_file and not path.exists():
            error(f"Pfad '{path}' existiert nicht.")
            continue
        return path.resolve()


def ask_jar_path(prompt: str = "Pfad zur JAR-Datei oder zum Ordner") -> Path:
    """Fragt nach einer JAR-Datei oder einem Ordner. Bei einem Ordner werden
    die enthaltenen .jar-Dateien aufgelistet; gibt es nur eine, wird sie
    automatisch ausgewaehlt."""
    while True:
        raw = ask(prompt, required=True)
        path = Path(raw).expanduser()

        if path.is_dir():
            jars = sorted(path.glob("*.jar"))
            if not jars:
                error(f"Im Ordner '{path}' wurden keine .jar-Dateien gefunden.")
                continue
            if len(jars) == 1:
                print(f"Gefunden: {jars[0].name}")
                return jars[0].resolve()
            print()
            print(f"Gefundene JAR-Dateien in '{path}':")
            for i, jar in enumerate(jars, start=1):
                print(f"  [{i}] {jar.name}")
            while True:
                choice = ask("Auswahl", default="1", required=True)
                if choice.isdigit() and 1 <= int(choice) <= len(jars):
                    return jars[int(choice) - 1].resolve()
                error(f"Ungueltige Auswahl '{choice}'.")

        if path.is_file():
            return path.resolve()

        error(f"Pfad '{path}' existiert nicht.")


def resolve_binary_path(raw: str, binary_name: str) -> Path | None:
    path = Path(raw).expanduser()
    if path.is_dir():
        candidate = path / "bin" / binary_name
        if candidate.is_file():
            return candidate.resolve()
        error(f"In '{path}' wurde kein 'bin/{binary_name}' gefunden.")
        return None
    if path.is_file():
        return path.resolve()
    error(f"'{path}' ist weder ein gueltiges Verzeichnis noch eine Datei.")
    return None


def ask_custom_environment(
    kind_label: str, env_key: str, binary_name: str, store: dict
) -> str:
    """Fragt nach *_HOME oder direkt nach dem Interpreter-Pfad und bietet an,
    den Pfad fuer kuenftige Laeufe in environments.json zu speichern."""
    while True:
        raw = ask(
            f"{kind_label} (Verzeichnis oder Pfad zur '{binary_name}'-Binary)",
            required=True,
        )
        resolved = resolve_binary_path(raw, binary_name)
        if resolved is not None:
            break

    path_str = str(resolved)
    if ask_yes_no("Diesen Pfad fuer kuenftige Laeufe speichern?", default=True):
        version = get_version(path_str, env_key)
        add_entry(store, env_key, path_str, version, source="custom")
        save_environments(store)
        print(f"Gespeichert: {path_str} ({version})")
    return path_str


def ask_environment(kind_label: str, env_key: str, binary_name: str) -> str:
    """Laesst per Nummer eine von search_env.py gefundene bzw. zuvor
    gespeicherte Installation waehlen, alternativ einen eigenen Pfad."""
    store = load_environments()
    entries = store.get(env_key, [])

    if not entries:
        print(
            f"Keine gespeicherten {kind_label}-Installationen gefunden (vorher "
            "'search_env.py' ausfuehren, um automatisch zu suchen)."
        )
        return ask_custom_environment(kind_label, env_key, binary_name, store)

    print()
    print(f"Gefundene {kind_label}-Installationen:")
    for i, entry in enumerate(entries, start=1):
        tag = "custom" if entry.get("source") == "custom" else "gefunden"
        print(f"  [{i}] {entry['path']}  ({entry['version']}, {tag})")
    print("  [0] Eigenen Pfad angeben")

    while True:
        choice = ask("Auswahl", default="1", required=True)
        if choice == "0":
            return ask_custom_environment(kind_label, env_key, binary_name, store)
        if choice.isdigit() and 1 <= int(choice) <= len(entries):
            return entries[int(choice) - 1]["path"]
        error(f"Ungueltige Auswahl '{choice}'.")


UNIT_NAME_RE_MSG = "Erlaubt sind Buchstaben, Ziffern, '_', '-', '.', '@'."


def ask_unit_name(default: str) -> str:
    import re

    pattern = re.compile(r"^[A-Za-z0-9_.@-]+$")
    while True:
        name = ask("Unit-Name (ohne .service)", default=default, required=True)
        if pattern.match(name):
            return name
        error(f"Ungueltiger Unit-Name '{name}'. {UNIT_NAME_RE_MSG}")


def escape_specifiers(value: str) -> str:
    """Escaped '%', damit systemd es nicht als Specifier (z.B. %h, %d)
    ersetzt."""
    return value.replace("%", "%%")


# Zeichen, bei denen systemd ein Argument ohne Anfuehrungszeichen anders
# zerlegt oder interpretiert als gemeint.
_QUOTE_TRIGGERS = frozenset("\"'\\;")


def quote_exec_arg(arg: str, force: bool = False) -> str:
    """Bereitet ein einzelnes Argument fuer ExecStart= auf.

    '%' wird immer als '%%' escaped. Enthaelt das Argument Leerraum,
    Anfuehrungszeichen, Backslash oder ';' (oder ist force gesetzt), wird
    es in doppelte Anfuehrungszeichen gesetzt; '\\' und '"' werden darin
    per Backslash escaped. '$' bleibt unveraendert, damit Variablen aus
    einer EnvironmentFile weiterhin per ${VAR} nutzbar sind."""
    needs_quotes = (
        force or not arg or any(c.isspace() or c in _QUOTE_TRIGGERS for c in arg)
    )
    escaped = escape_specifiers(arg)
    if not needs_quotes:
        return escaped
    escaped = escaped.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def split_params(raw: str) -> list[str]:
    """Zerlegt eingegebene Parameter wie eine Shell (Anfuehrungszeichen
    halten Argumente mit Leerzeichen zusammen). Wirft ValueError bei
    unvollstaendigen Anfuehrungszeichen."""
    return shlex.split(raw)


def ask_params(prompt: str) -> list[str]:
    while True:
        raw = ask(prompt)
        try:
            return split_params(raw)
        except ValueError as exc:
            error(
                f"Parameter lassen sich nicht zerlegen ({exc}). "
                "Anfuehrungszeichen pruefen."
            )


def build_exec_start(
    interpreter: str,
    interpreter_args: Sequence[str],
    target: Path,
    app_args: Sequence[str],
    is_jar: bool,
) -> str:
    parts = [quote_exec_arg(interpreter, force=True)]
    parts.extend(quote_exec_arg(arg) for arg in interpreter_args)
    if is_jar:
        parts.append("-jar")
    parts.append(quote_exec_arg(str(target), force=True))
    parts.extend(quote_exec_arg(arg) for arg in app_args)
    return " ".join(parts)


def main() -> None:
    print("== systemd User Unit Generator ==")
    print()

    kind = ask_choice(
        "Art der Anwendung:",
        {"1": "Java (JAR)", "2": "Python-Skript"},
        default="1",
    )
    is_java = kind == "1"

    if is_java:
        interpreter = ask_environment("Java", "java", "java")
        target = ask_jar_path("Pfad zur JAR-Datei oder zum Ordner")
        interpreter_args = ask_params(
            "Zusaetzliche JVM-Parameter (z.B. -Xmx512m -Dspring.profiles.active=prod)"
        )
    else:
        interpreter = ask_environment("Python", "python", "python3")
        target = ask_existing_path("Pfad zum Python-Skript")
        interpreter_args = ask_params("Zusaetzliche Interpreter-Parameter (z.B. -O)")

    app_args = ask_params("Programm-Argumente (Argumente fuer die Anwendung selbst)")

    env_file = ""
    if ask_yes_no("Environment-File verwenden (EnvironmentFile=)?", default=False):
        env_path = ask_existing_path("Pfad zum Environment-File", must_be_file=True)
        env_file = str(env_path)

    default_workdir = str(target.parent)
    workdir = ask("WorkingDirectory", default=default_workdir, required=True)
    workdir_path = Path(workdir).expanduser()
    if not workdir_path.is_dir():
        die(f"WorkingDirectory '{workdir_path}' existiert nicht.")

    restart_policy = ask_choice(
        "Restart-Policy:",
        {"1": "on-failure", "2": "always", "3": "no"},
        default="1",
    )
    restart_map = {"1": "on-failure", "2": "always", "3": "no"}
    restart = restart_map[restart_policy]

    default_name = target.stem
    unit_name = ask_unit_name(default_name)

    default_description = f"{target.name} ({'Java' if is_java else 'Python'})"
    description = ask("Beschreibung", default=default_description, required=True)

    exec_start = build_exec_start(
        interpreter, interpreter_args, target, app_args, is_java
    )

    lines = [
        "[Unit]",
        f"Description={escape_specifiers(description)}",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"WorkingDirectory={escape_specifiers(str(workdir_path.resolve()))}",
    ]
    if env_file:
        lines.append(f"EnvironmentFile={escape_specifiers(env_file)}")
    lines.extend(
        [
            f"ExecStart={exec_start}",
            f"Restart={restart}",
            "RestartSec=5",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )
    unit_content = "\n".join(lines)

    print()
    print(f"-- Vorschau: {unit_name}.service --")
    print(unit_content)

    unit_path = UNIT_DIR / f"{unit_name}.service"
    if unit_path.exists() and not ask_yes_no(
        f"'{unit_path}' existiert bereits. Ueberschreiben?", default=False
    ):
        print("Abgebrochen.")
        sys.exit(0)

    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    unit_path.write_text(unit_content, encoding="utf-8")
    print()
    print(f"Unit geschrieben nach: {unit_path}")

    if ask_yes_no("'systemctl --user daemon-reload' jetzt ausfuehren?", default=True):
        run_systemctl(["daemon-reload"])

    if ask_yes_no(
        f"Unit '{unit_name}' jetzt aktivieren und starten (enable --now)?",
        default=False,
    ):
        run_systemctl(["enable", "--now", f"{unit_name}.service"])

    print()
    print("Fertig.")
    print(f"  Status pruefen: systemctl --user status {unit_name}.service")
    print(f"  Logs ansehen:   journalctl --user -u {unit_name}.service -f")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()
        die("Abgebrochen.")
