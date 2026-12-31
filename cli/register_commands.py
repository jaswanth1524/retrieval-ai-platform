"""``docrag registers``: extractions the server keeps as tables (REGISTER_STORE_PATH)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, TextIO

from cli.client import DocragClient, DocragError

# The server's largest page.
_PAGE_ROWS = 500


def _find(client: DocragClient, wanted: str) -> dict[str, Any]:
    """The register with this id or name. A name two have is not guessed."""

    registers = client.registers()
    named = [each for each in registers if each["id"] == wanted] or [
        each for each in registers if str(each["name"]).casefold() == wanted.casefold()
    ]
    if not named:
        raise DocragError(f"no register {wanted} in this workspace")
    if len(named) > 1:
        ids = ", ".join(str(each["id"]) for each in named)
        raise DocragError(f"{len(named)} registers are named {wanted}: give an id ({ids})")
    return named[0]


def _print_register(register: dict[str, Any], out: TextIO) -> None:
    print(f"{register['id']}  {register['name']}", file=out)
    print(f"  fields: {', '.join(field['name'] for field in register['fields'])}", file=out)
    state = f"{register['documents']} document(s)"
    if register.get("tags"):
        state += f" tagged {', '.join(register['tags'])}"
    elif register.get("all_documents"):
        state += ", every one here"
    if register.get("waiting"):
        state += f", {register['waiting']} to read"
    if register.get("failed"):
        state += f", {register['failed']} couldn't be read"
    if not register.get("updating"):
        state += "; not kept up to date (EXTRACTION_ENABLED is off)"
    print(f"  {state}", file=out)


def _value_text(value: dict[str, Any]) -> str:
    status = value.get("status")
    if status in ("not_found", "not_read"):
        return str(status).replace("_", " ")
    pages = ", ".join(str(page) for page in dict.fromkeys(s["page"] for s in value["sources"]))
    where = f"p. {pages}" if pages else "no source cited"
    if status == "not_in_source":
        where += " doesn't state it"
    return f"{value.get('value')} ({where})"


def _print_row(row: dict[str, Any], out: TextIO) -> None:
    values = row.get("values") or []
    notes = {
        "changed": "changed since, to be read again",
        "waiting": "not read yet",
        "failed": f"{'not read again' if values else 'not read'}: {row.get('error')}",
    }
    said = [notes.get(str(row.get("state")), ""), row.get("incomplete") or ""]
    if row.get("truncated") or row.get("prompt_cut"):
        said.append("cut short: fields may be missing")
    note = "; ".join(each for each in said if each)
    print(f"{row['filename']} ({note})" if note else row["filename"], file=out)
    for value in values:
        print(f"  {value['field']}: {_value_text({'sources': [], **value})}", file=out)
    if row.get("uncertain"):
        print(f"  not compared: {', '.join(row['uncertain'])}", file=out)


def _show(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    register_id = str(_find(client, args.register)["id"])
    view = {"filters": args.filter or [], "sort": args.sort, "descending": args.desc}
    if args.csv:
        out.write(client.register_csv(register_id, **view).replace("\r\n", "\n"))
        return 0
    page = client.register(register_id, limit=_PAGE_ROWS, **view)
    rows = list(page["rows"])
    while page["rows"] and len(rows) < page["total"]:
        page = client.register(register_id, offset=len(rows), limit=_PAGE_ROWS, **view)
        rows += page["rows"]
    if args.json:
        print(json.dumps({**page, "rows": rows}), file=out)
        return 0
    for row in rows:
        _print_row(row, out)
    said = f"{page['total']} document(s)"
    if page["uncertain"]:
        said += f"; {page['uncertain']} couldn't be compared and stay listed"
    print(said, file=out)
    return 0


def cmd_registers(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """``list`` them, ``show`` one's rows (filtered, sorted, as CSV), ``rename`` it, ``run``
    it (read what waits or failed now) or ``delete`` it. One is named by its id or name."""

    if args.action != "list" and not args.register:
        print(f"error: registers {args.action} needs a register", file=sys.stderr)
        return 2
    if args.action == "rename" and not args.name:
        print("error: registers rename needs the new name", file=sys.stderr)
        return 2
    if args.action == "show":
        return _show(client, args, out)
    if args.action == "list":
        registers = client.registers()
        if args.json:
            print(json.dumps(registers), file=out)
            return 0
        for each in registers:
            _print_register(each, out)
        if not registers:
            print("no registers in this workspace", file=out)
        return 0
    register_id = str(_find(client, args.register)["id"])
    if args.action == "delete":
        client.delete_register(register_id)
        said = json.dumps({"deleted": register_id}) if args.json else f"deleted {register_id}"
        print(said, file=out)
        return 0
    if args.action == "rename":
        register = client.rename_register(register_id, args.name)
        said = f"renamed {register_id}: {register['name']}"
    else:
        register = client.run_register(register_id)
        said = f"reading {register['waiting']} document(s): see `registers show {register_id}`"
    print(json.dumps(register) if args.json else said, file=out)
    return 0
