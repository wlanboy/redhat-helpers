"""Die Kommandos der Kommandozeile, je eine Funktion cmd_<name>(args) -> Exit-Code.

Lesende Kommandos (search, clients, count, show, export) arbeiten nur auf der DB
und zeigen nur, was in den ACLs selbst steht, nichts Geerbtes.
Ändernde Kommandos (add, replace, remove, restore) laufen alle gleich ab:
    1. refresh():  Stand einlesen (fsimage oder live), DB neu schreiben
    2. plan_*():   Liste Change berechnen (changes.py)
    3. recheck():  die betroffenen Pfade live nachlesen, dann neu planen
    4. execute():  Plan zeigen, mit --apply Backup + schreiben + nachprüfen
plan add/replace/remove macht nur Schritt 2, auf dem Stand der DB und ohne
HDFS, und schreibt den Plan als CSV im Format der Backups.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from hdfs.acl import client_id, covers, group_id
from hdfs.changes import plan_add, plan_remove, plan_replace, plan_restore
from hdfs.common import HdfsError, UsageError, info, natural_key
from hdfs.fsimage import find_fsimage
from hdfs.hdfs_client import Hdfs, write_script
from hdfs.output import output
from hdfs.permissions import active
from hdfs.store import (
    load_nodes,
    open_db,
    read_backup,
    save,
    write_backup,
    write_changes,
)


def base_dir(value: str) -> str:
    value = value.rstrip("/")
    if not value.startswith("/"):
        raise UsageError("--base-dir muss ein absoluter Pfad unterhalb von / sein.")
    return value


def owner_id(value: str) -> str:
    """Neuer Besitzer von der Kommandozeile: Gruppe ('.' + voller DN) oder clientid.

    Ohne Präfix wird wie überall ein '@' ergänzt. "newapp" als User zum
    Besitzer zu machen wäre ein naheliegender Tippfehler, der die clientid
    aussperrt; User als neuer Besitzer gehen deshalb nicht.
    """
    value = value.strip()
    if value.startswith("."):
        return group_id(value)
    if value.startswith("#"):
        raise UsageError(
            f"'{value}': Gruppen beginnen mit '.' und vollem DN, "
            "z. B. .cn=admins,ou=groups,dc=firma."
        )
    return client_id(value)


def selected_accounts(args: argparse.Namespace) -> set | None:
    """--account als volle Pfade (Name oder Pfad erlaubt), None = alle Accounts."""
    if not args.account:
        return None
    base = base_dir(args.base_dir)
    selected = set()
    for value in args.account:
        path = (
            value.rstrip("/") if value.startswith("/") else f"{base}/{value.strip('/')}"
        )
        rest = path[len(base) + 1 :] if path.startswith(base + "/") else ""
        if not rest or "/" in rest:
            raise UsageError(f"--account {value}: kein Account direkt unter {base}.")
        selected.add(path)
    return selected


def migration_scope(args: argparse.Namespace, nodes: dict) -> dict:
    """Die Pfade, die add/replace anfassen dürfen.

    Default nur Container (zweite Ebene unter --base-dir und tiefer), mit
    --accounts auch die Accounts (erste Ebene). --account schränkt auf
    einzelne Accounts ein. nodes selbst bleibt vollständig, damit die DB
    weiter alle Pfade enthält.
    """
    prefix = base_dir(args.base_dir) + "/"
    selected = selected_accounts(args)
    if selected is not None:
        missing = sorted(selected - nodes.keys(), key=natural_key)
        if missing:
            raise UsageError(f"Account nicht gefunden: {', '.join(missing)}")
    scope = {}
    for path, raw in nodes.items():
        if not path.startswith(prefix):
            continue
        account, _, rest = path[len(prefix) :].partition("/")
        if not rest and not args.accounts:
            continue
        if selected is not None and prefix + account not in selected:
            continue
        scope[path] = raw
    return scope


def refresh(args: argparse.Namespace, hdfs: Hdfs) -> tuple:
    """Stand einlesen und die DB neu schreiben; liefert ({pfad: roh_acl oder None}, quelle).

    Standard ist das fsimage neben der DB: kein Zugriff auf den NameNode, aber
    so alt wie der Checkpoint. Mit --live wird HDFS direkt gelesen.
    """
    base = base_dir(args.base_dir)
    if args.live:
        nodes = hdfs.read_acls(base, args.attr, args.depth)
        source = "live"
    else:
        image = (
            Path(args.fsimage)
            if args.fsimage
            else find_fsimage(Path(args.db).resolve().parent)
        )
        nodes = hdfs.read_fsimage(image, base, args.attr, args.depth)
        stamp = datetime.fromtimestamp(image.stat().st_mtime).isoformat(
            timespec="seconds"
        )
        source = f"{image.name} (Datei vom {stamp})"
    if not nodes:
        raise HdfsError(f"Unter {base} wurden keine Pfade gefunden.")
    save(Path(args.db), base, args.attr, args.depth, source, nodes)
    with_acl = sum(raw is not None for raw in nodes.values())
    info(
        f"{len(nodes)} Pfade, {with_acl} mit {args.attr}, aus {source} gespeichert in {args.db}"
    )
    return nodes, source


def recheck(args: argparse.Namespace, hdfs: Hdfs, nodes: dict, paths: list) -> dict:
    """Liest die betroffenen Pfade live nach und übernimmt ihre aktuellen Werte.

    Der eingelesene Stand (vor allem das fsimage) kann veraltet sein. Geplant
    wird deshalb ein zweites Mal auf den aktuellen Werten der Pfade, die der
    erste Plan ändern würde. Das kostet nur einen Lesezugriff je betroffenem
    Pfad. Pfade, die erst seit dem Einlesen betroffen sind, fehlen weiterhin.
    """
    if not paths:
        return nodes
    live = hdfs.read_paths(paths, args.attr)
    changed = sum(path in live and live[path] != nodes.get(path) for path in paths)
    for path in paths:
        if path in live:
            nodes[path] = live[path]
        else:
            nodes.pop(path, None)  # gelöscht: nicht anfassen (andere Fehler brechen ab)
    info(
        f"{len(paths)} betroffene Pfade live nachgelesen: {changed} seitdem geändert, "
        f"{len(paths) - len(live)} gelöscht"
    )
    return nodes


def show_changes(changes: list) -> None:
    """Sortiert die Changes und zeigt je Pfad alt/neu (execute und plan)."""
    changes.sort(key=lambda c: natural_key(c.path))
    for change in changes:
        print(change.path)
        print(f"  alt: {change.old if change.old is not None else '(kein Attribut)'}")
        print(
            f"  neu: {change.new if change.new is not None else '(Attribut entfernen)'}"
        )
    if changes:
        print(f"{len(changes)} Pfade betroffen.")
    else:
        print("Keine Änderungen nötig.")


def execute(
    args: argparse.Namespace,
    hdfs: Hdfs,
    label: str,
    changes: list,
    nodes: dict,
    source: str,
) -> int:
    """Gemeinsamer Ablauf aller ändernden Kommandos.

    Ohne --apply endet er nach der Anzeige (Dry-Run). Mit --generate DATEI:
    Backup schreiben und die Änderungen als Shell-Skript mit "hadoop fs"
    ausgeben, HDFS bleibt unverändert. Mit --apply:
    Backup schreiben, dann HDFS ändern, dann die geänderten Pfade neu lesen
    und mit dem geplanten Wert vergleichen. Die DB bekommt die gelesenen Werte.
    Exit-Code 1, wenn ein Aufruf fehlschlug oder ein Wert nicht stimmt.
    """
    show_changes(changes)
    if not changes:
        return 0
    if args.generate:
        # Backup auch hier: wer das Skript ausführt, kann danach mit restore zurück
        backup = write_backup(Path(args.db), label, changes)
        script = Path(args.generate)
        write_script(
            script,
            changes,
            args.attr,
            [
                f"hdfs-acl {label}: {len(changes)} Pfade, erzeugt {datetime.now().isoformat(timespec='seconds')}",
                f"geplant auf: {source}",
                f"zurückdrehen: uv run main.py restore {backup} --apply",
            ],
        )
        print(f"Backup: {backup}  (zurückdrehen mit: restore {backup})")
        print(f"Skript: {script}  (nichts geschrieben, Skript prüfen und ausführen)")
        return 0
    if not args.apply:
        print("Dry-Run: nichts geschrieben. Mit --apply ausführen.")
        return 0

    # Backup vor dem ersten Schreibzugriff, damit auch ein Abbruch mittendrin
    # mit restore zurückgedreht werden kann
    backup = write_backup(Path(args.db), label, changes)
    print(f"Backup: {backup}  (zurückdrehen mit: restore {backup})")
    errors = hdfs.write(changes, args.attr)
    for error in errors:
        print(f"Fehler: {error}", file=sys.stderr)

    # Nachprüfen: der Exit-Code von setfattr allein reicht nicht, gelesen wird
    # der tatsächliche Wert. Nebenbei kommt die DB auf den neuen Stand.
    # strict=False: nach dem Schreiben nicht abbrechen, ein nicht lesbarer Pfad
    # zählt unten als Fehler, und die DB bekommt trotzdem die gelesenen Werte
    live = hdfs.read_paths([c.path for c in changes], args.attr, strict=False)
    mismatches = [c for c in changes if c.path not in live or live[c.path] != c.new]
    for change in mismatches:
        actual = repr(live[change.path]) if change.path in live else "(nicht lesbar)"
        print(f"Fehler: {change.path} hat nach dem Schreiben {actual}", file=sys.stderr)
    nodes.update(live)
    save(
        Path(args.db),
        base_dir(args.base_dir),
        args.attr,
        args.depth,
        f"{source} + {label}",
        nodes,
    )
    if errors or mismatches:
        return 1
    print(f"OK: {len(changes)} Pfade geändert und geprüft.")
    return 0


# --- lesende Kommandos --------------------------------------------------------


def cmd_collect(args: argparse.Namespace) -> int:
    refresh(args, Hdfs(args.parallel, args.hadoop_version))
    con = sqlite3.connect(args.db)
    clients = con.execute("SELECT COUNT(DISTINCT clientid) FROM rights").fetchone()[0]
    print(f"{clients} clientids in ACLs.")
    problems = con.execute(
        "SELECT path, problems FROM node WHERE problems IS NOT NULL"
    ).fetchall()
    for path, problem in sorted(problems, key=lambda r: natural_key(r[0])):
        print(f"Warnung: {path}: {problem}")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    """Pfade, deren ACL die clientid nennt (Besitzer oder Eintrag), mit Roh-ACL."""
    pattern = client_id(args.clientid, allow_glob=True)
    con = open_db(Path(args.db))
    found = con.execute(
        """SELECT r.path, r.clientid, r.perm, r.owner, n.acl
           FROM rights r JOIN node n ON n.path = r.path
           WHERE r.clientid GLOB ?""",
        (pattern,),
    )
    # --perm/--has-bits als Zahl oder Namen aus der Rechte-Tabelle
    table = active()
    exact = table.parse(args.perm) if args.perm is not None else None
    bits = table.parse(args.has_bits) if args.has_bits is not None else None
    rows = [
        (path, clientid, perm, table.describe(perm), bool(owner), acl)
        for path, clientid, perm, owner, acl in found
        if (exact is None or perm == exact) and (bits is None or covers(perm, bits))
    ]
    rows.sort(key=lambda r: (natural_key(r[1]), natural_key(r[0])))
    output(["path", "clientid", "perm", "rights", "owner", "acl"], rows, args.format)
    info(f"{len(rows)} Treffer")
    return 0


def cmd_clients(args: argparse.Namespace) -> int:
    con = open_db(Path(args.db))
    # perms: wie oft welche Maske vorkommt, z. B. "1:12 3:40 19:2"
    perms = {}
    for clientid, perm, count in con.execute(
        "SELECT clientid, perm, COUNT(*) FROM rights GROUP BY clientid, perm ORDER BY perm"
    ):
        perms.setdefault(clientid, []).append(f"{perm}:{count}")
    rows = [
        (clientid, paths, " ".join(perms[clientid]), owner)
        for clientid, paths, owner in con.execute(
            "SELECT clientid, COUNT(*), SUM(owner) FROM rights GROUP BY clientid"
        )
    ]
    rows.sort(key=lambda r: natural_key(r[0]))
    output(["clientid", "acls", "perms", "owner"], rows, args.format)
    return 0


def cmd_count(args: argparse.Namespace) -> int:
    con = open_db(Path(args.db))
    queries = [
        ("paths", "alle eingesammelten Pfade", "SELECT COUNT(*) FROM node"),
        (
            "paths_with_acl",
            "Pfade mit ACL",
            "SELECT COUNT(*) FROM node WHERE acl IS NOT NULL",
        ),
        (
            "paths_with_problems",
            "ACLs mit Formatfehlern",
            "SELECT COUNT(*) FROM node WHERE problems IS NOT NULL",
        ),
        (
            "entries",
            "ACL-Einträge inkl. Besitzer (Tabelle entry)",
            "SELECT COUNT(*) FROM entry",
        ),
        (
            "entries_client",
            "davon clientids",
            "SELECT COUNT(*) FROM entry WHERE kind = 'client'",
        ),
        (
            "entries_group",
            "davon Gruppen",
            "SELECT COUNT(*) FROM entry WHERE kind = 'group'",
        ),
        (
            "entries_owner",
            "davon Besitzer",
            "SELECT COUNT(*) FROM entry WHERE owner = 1",
        ),
        (
            "rights",
            "Rechte Pfad/clientid (Tabelle rights)",
            "SELECT COUNT(*) FROM rights",
        ),
        (
            "clientids",
            "clientids in ACLs",
            "SELECT COUNT(DISTINCT clientid) FROM rights",
        ),
    ]
    rows = [(name, con.execute(sql).fetchone()[0], text) for name, text, sql in queries]
    output(["name", "count", "description"], rows, args.format)
    return 0


def rights_suffix(perm: int) -> str:
    """' [READ_WRITE]' für show; leer, wenn die Rechte-Tabelle keine Namen hat."""
    names = active().describe(perm)
    return f" [{names}]" if names else ""


def cmd_show(args: argparse.Namespace) -> int:
    con = open_db(Path(args.db))
    path = args.path.rstrip("/")
    row = con.execute(
        "SELECT acl, problems FROM node WHERE path = ?", (path,)
    ).fetchone()
    if row is None:
        raise UsageError(f"{path} ist nicht eingesammelt.")
    acl, problems = row
    print(f"Pfad:    {path}")
    print(f"ACL:     {acl if acl is not None else '(keine)'}")
    if problems:
        print(f"Warnung: {problems}")
    if acl is None:
        return 0
    rights = con.execute(
        "SELECT clientid, perm, owner FROM rights WHERE path = ?", (path,)
    ).fetchall()
    rights.sort(key=lambda r: natural_key(r[0]))
    print(
        "Rechte:  "
        + (
            ", ".join(
                f"{clientid}={perm}{rights_suffix(perm)}"
                + (" (Besitzer)" if owner else "")
                for clientid, perm, owner in rights
            )
            or "keine clientid"
        )
    )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    con = open_db(Path(args.db))
    rows = con.execute("SELECT path, clientid, perm FROM rights").fetchall()
    # gleiche Sortierung wie test.sh (sort -V), damit ein diff gegen expected.csv passt
    rows.sort(key=lambda r: (natural_key(r[0]), natural_key(r[1])))
    columns = ["path", "clientid", "perm"]
    if args.output:
        with open(args.output, "w", newline="") as file:
            output(columns, rows, "csv", file)
        info(f"{len(rows)} Zeilen nach {args.output}")
    else:
        output(columns, rows, "csv")
    return 0


# --- ändernde Kommandos -------------------------------------------------------


def scope_note(args: argparse.Namespace) -> str:
    note = "" if args.accounts else " eines Containers (Accounts mit --accounts)"
    if args.account:
        note += f" unter {', '.join(args.account)}"
    return note


# Argumente prüfen, bevor etwas eingelesen wird; gemeinsam für add/replace/remove
# und plan add/replace/remove


def add_request(args: argparse.Namespace) -> tuple:
    """(QUELLE, NEU, Recht oder None) für add."""
    source, new = client_id(args.source), client_id(args.new)
    if source == new:
        raise UsageError("QUELLE und NEU sind gleich.")
    # --permission: NEU bekommt überall dieses Recht statt der Bits von QUELLE
    perm = active().parse(args.permission) if args.permission is not None else None
    return source, new, perm


def replace_request(args: argparse.Namespace) -> tuple:
    """(ALT, NEU) für replace."""
    old, new = client_id(args.old), client_id(args.new)
    if old == new:
        raise UsageError("ALT und NEU sind gleich.")
    return old, new


def remove_request(args: argparse.Namespace) -> tuple:
    """(clientid, neuer Besitzer oder None) für remove."""
    clientid = client_id(args.clientid)
    new_owner = owner_id(args.new_owner) if args.new_owner else None
    if new_owner == clientid:
        raise UsageError(
            f"--new-owner {new_owner} ist die clientid, die entfernt werden soll."
        )
    return clientid, new_owner


def report_owned(clientid: str, owned: list) -> None:
    """remove: Pfade, an denen clientid Besitzer ist und die ohne --new-owner bleiben."""
    print(
        f"Übersprungen: {clientid} ist Besitzer von {len(owned)} Pfaden (--new-owner angeben):",
        file=sys.stderr,
    )
    for path in sorted(owned, key=natural_key):
        print(f"  {path}", file=sys.stderr)


def cmd_add(args: argparse.Namespace) -> int:
    source, new, perm = add_request(args)
    hdfs = Hdfs(args.parallel, args.hadoop_version)
    nodes, origin = refresh(args, hdfs)
    changes, _ = plan_add(migration_scope(args, nodes), source, new, perm)
    nodes = recheck(args, hdfs, nodes, [c.path for c in changes])
    changes, found = plan_add(migration_scope(args, nodes), source, new, perm)
    if not found:
        print(f"{source} steht in keiner ACL{scope_note(args)}.")
        return 0
    return execute(args, hdfs, f"add-{new[1:]}", changes, nodes, origin)


def cmd_replace(args: argparse.Namespace) -> int:
    old, new = replace_request(args)
    hdfs = Hdfs(args.parallel, args.hadoop_version)
    nodes, origin = refresh(args, hdfs)
    nodes = recheck(
        args,
        hdfs,
        nodes,
        [c.path for c in plan_replace(migration_scope(args, nodes), old, new)],
    )
    changes = plan_replace(migration_scope(args, nodes), old, new)
    if not changes:
        print(f"{old} steht in keiner ACL{scope_note(args)}.")
        return 0
    return execute(args, hdfs, f"replace-{old[1:]}-{new[1:]}", changes, nodes, origin)


def cmd_remove(args: argparse.Namespace) -> int:
    clientid, new_owner = remove_request(args)
    hdfs = Hdfs(args.parallel, args.hadoop_version)
    nodes, origin = refresh(args, hdfs)
    changes, owned = plan_remove(nodes, clientid, new_owner)
    nodes = recheck(args, hdfs, nodes, [c.path for c in changes] + owned)
    changes, owned = plan_remove(nodes, clientid, new_owner)
    rc = execute(args, hdfs, f"remove-{clientid[1:]}", changes, nodes, origin)
    if owned:
        report_owned(clientid, owned)
        # Exit-Code 2 = teilweise erledigt; ein echter Fehler (1) hat Vorrang
        return rc or 2
    return rc


def cmd_restore(args: argparse.Namespace) -> int:
    backup = read_backup(args.backup)
    hdfs = Hdfs(args.parallel, args.hadoop_version)
    nodes, origin = refresh(args, hdfs)
    # die Pfade des Backups immer live lesen: das fsimage kennt die
    # Änderungen, die zurückgedreht werden sollen, meist noch gar nicht
    nodes = recheck(args, hdfs, nodes, [entry.path for entry in backup])
    changes, conflicts = plan_restore(nodes, backup, args.force)
    rc = execute(args, hdfs, "restore", changes, nodes, origin)
    if conflicts:
        print(
            f"Übersprungen ({len(conflicts)}, mit --force trotzdem zurücksetzen):",
            file=sys.stderr,
        )
        for conflict in conflicts:
            print(f"  {conflict}", file=sys.stderr)
        return rc or 2
    return rc


def cmd_plan(args: argparse.Namespace) -> int:
    """plan add/replace/remove: Plan auf dem Stand der DB, ohne HDFS, als CSV.

    Die CSV hat das Format der Backups (path;old;new;empty). Läuft die
    Änderung danach mit --apply, dreht restore mit dieser Datei die geplanten
    Pfade zurück; Pfade, die das echte Kommando anders geschrieben hat (es
    liest live nach), meldet restore als Konflikt, statt sie anzufassen.
    """
    owned, owner = [], ""  # owner: remove ohne --new-owner, für report_owned
    if args.action == "add":
        source, new, perm = add_request(args)
        nodes, meta = load_nodes(Path(args.db))
        # migration_scope und selected_accounts lesen den Basisordner aus args
        args.base_dir = meta["base_dir"]
        changes, found = plan_add(migration_scope(args, nodes), source, new, perm)
        if not found:
            print(f"{source} steht in keiner ACL{scope_note(args)}.")
            return 0
        label = f"add-{new[1:]}"
    elif args.action == "replace":
        old, new = replace_request(args)
        nodes, meta = load_nodes(Path(args.db))
        args.base_dir = meta["base_dir"]
        changes = plan_replace(migration_scope(args, nodes), old, new)
        if not changes:
            print(f"{old} steht in keiner ACL{scope_note(args)}.")
            return 0
        label = f"replace-{old[1:]}-{new[1:]}"
    else:
        clientid, new_owner = remove_request(args)
        nodes, meta = load_nodes(Path(args.db))
        changes, owned = plan_remove(nodes, clientid, new_owner)
        label, owner = f"remove-{clientid[1:]}", clientid

    show_changes(changes)
    if changes:
        if args.output:
            target = Path(args.output)
            with target.open("w", newline="") as file:
                write_changes(file, changes)
        else:
            target = write_backup(Path(args.db), label, changes, kind="plan")
        print(
            f"Plan: {target}  (Stand der DB vom {meta['collected_at']}, nichts geschrieben)"
        )
    if owned:
        report_owned(owner, owned)
        return 2
    return 0
