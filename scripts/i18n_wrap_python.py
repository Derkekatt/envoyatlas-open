"""Audit helper for marking existing Norwegian Python UI strings for gettext.

Run manually, review the diff, and supply reviewed translations separately.
It never reads application data and does not translate user-authored content.
"""
import ast
import json
from pathlib import Path
import re


SHORT_LABELS = set("""Kart Startoppsett Partinavn Beskrivelse Adgang Åpent Passordbeskyttet
Brukernavn Passord E-postadresse Navn Terreng Sjø Land Kyst Automatisk Regioner
Antall Felles Privat Gruppe Medlem Administrator Moderator Spiller Tilskuer
Ny Løst Avvist Annet Trakassering Advarsel Suspendert Utestengt Bekreftet
Minutter Timer Dager minutter timer dager dag time minutt sekund sekunder
Hold Flytt Retrett Bygg Fjern Støtt Hær Flåte Hæren Flåten Vår Høst Vinter
Overgitt Eliminert Aktiv Alfabetisk Søk Arrangør Kategori Ja Nei Ukjent
Synlig Skjult På Av Avbrutt Fullført Utkast Lagret Offentlig Nøytral
Godkjent Blokkert Landregion Øy Kanaler Hjemmesentre Hjemmesenter Forsyningssentre
Kartmal Kartmaler Partimaler Tilgjengelig Innland Kystregion Tekstur Forbindelser
Kartverksted Hjelp Informasjon Publisert Privatperson Inaktiv Rapport Support
Navneendring Profilbilde Timeout Tilbakekalling Varsel Kontosperre Varighet
Dataadministrasjon Arkivert Mine Offisiell Status Kysten Tittel Videolenke Videofil
Videokilde Chat-timeout Seierskontroll Tiltak Begrunnelse Tilskuertilgang Tidsenhet
Partipassord Partiinnstillinger Vinner Systemmelding Territorium Startsenter
Nettstednavn Avsenderadresse Avsendernavn Svaradresse Emne Melding Svar
""".split())
SKIP_STRINGS = {"private, no-store", "private, no-cache, no-store, max-age=0", "M ", " L ",
                " / ", " – ", " — ", ": ", ", ", "utf-8", "UnicodeDecodeError"}
LANGUAGE = re.compile(r"[\u00e6\u00f8\u00e5\u00c6\u00d8\u00c5]")


def candidate(text):
    if not text.strip() or text in SKIP_STRINGS:
        return False
    if any(value in text for value in ("SELECT ", "UPDATE ", "INSERT ", "CREATE ", "DELETE ",
                                       "<svg", "<path", "xmlns=", "(?P<", "[0-9]", "^")):
        return False
    if text.startswith(("http://", "https://", "home/", "accounts/", "party/")):
        return False
    return bool(LANGUAGE.search(text) or text in SHORT_LABELS or
                (" " in text.strip() and re.search(r"[a-zA-Z]", text) and
                 not re.fullmatch(r"[\d.%:%-]+\s[\d.%:%-]+", text)))


def main():
    out = Path("locale/contributions")
    pending_path = out / "python_pending.json"
    locations_path = out / "python_locations.json"
    pending = json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.exists() else {}
    locations = json.loads(locations_path.read_text(encoding="utf-8")) if locations_path.exists() else {}
    edited = []
    for path in sorted(Path("home").glob("*.py")):
        if path.name.startswith(("test", "i18n_")):
            continue
        raw = path.read_bytes()
        source = raw.decode("utf-8-sig")
        tree = ast.parse(source)
        parents = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        byte_lines = source.encode("utf-8").splitlines(keepends=True)
        offsets = [0]
        for line in byte_lines:
            offsets.append(offsets[-1] + len(line))
        replacements = []

        def translated(node):
            current = node
            while id(current) in parents:
                current = parents[id(current)]
                if isinstance(current, ast.Call) and isinstance(current.func, ast.Name) and current.func.id in {
                        "gettext", "gettext_lazy", "ngettext", "ngettext_lazy"}:
                    return True
            return False

        def gettext_function(node):
            current = node
            while id(current) in parents:
                current = parents[id(current)]
                if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    return "gettext"
            return "gettext_lazy"

        def replace(node, value, message):
            begin = offsets[node.lineno - 1] + node.col_offset
            end = offsets[node.end_lineno - 1] + node.end_col_offset
            replacements.append((begin, end, value.encode("utf-8")))
            pending.setdefault(message, "")
            locations.setdefault(message, []).append(f"{path.as_posix()}:{node.lineno}")

        wrapped_fstrings = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.JoinedStr) or translated(node):
                continue
            parent = parents.get(id(node))
            if isinstance(parent, ast.FormattedValue):
                continue
            fixed = "".join(part.value for part in node.values if isinstance(part, ast.Constant))
            if not candidate(fixed):
                continue
            message, values, names = "", [], set()
            supported = True
            for part in node.values:
                if isinstance(part, ast.Constant):
                    message += part.value.replace("%", "%%")
                    continue
                expression = part.value
                if isinstance(expression, ast.Name):
                    name = expression.id
                elif isinstance(expression, ast.Attribute):
                    name = expression.attr
                elif isinstance(expression, ast.Subscript) and isinstance(expression.slice, ast.Constant) and isinstance(expression.slice.value, str):
                    name = expression.slice.value
                else:
                    name = f"value{len(values) + 1}"
                name = re.sub(r"\W", "_", name)
                if name in names:
                    name += str(len(values) + 1)
                names.add(name)
                fmt = "s" if part.conversion != 114 else "r"
                if part.format_spec:
                    if all(isinstance(item, ast.Constant) for item in part.format_spec.values):
                        fmt = "".join(item.value for item in part.format_spec.values)
                        if fmt.endswith("f") and fmt.startswith("."):
                            pass
                        elif fmt == "d":
                            pass
                        else:
                            supported = False
                    else:
                        supported = False
                message += f"%({name}){fmt}"
                values.append(f"{name!r}: {ast.unparse(expression)}")
            if not supported:
                continue
            expression = f"{gettext_function(node)}({message!r})"
            if values:
                expression = f"({expression} % {{{', '.join(values)}}})"
            replace(node, expression, message)
            wrapped_fstrings.update(id(item) for item in ast.walk(node))

        for node in ast.walk(tree):
            if id(node) in wrapped_fstrings or not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            parent = parents.get(id(node))
            if isinstance(parent, (ast.Expr, ast.JoinedStr, ast.Compare, ast.Import, ast.ImportFrom)) or translated(node):
                continue
            if isinstance(parent, ast.Dict) and any(node is key for key in parent.keys):
                continue
            if isinstance(parent, ast.Subscript) and node is parent.slice:
                continue
            if not candidate(node.value):
                continue
            replace(node, f"{gettext_function(node)}({node.value!r})", node.value)
        if not replacements:
            continue
        output = source.encode("utf-8")
        for begin, end, value in sorted(replacements, reverse=True):
            output = output[:begin] + value + output[end:]
        output = output.decode("utf-8")
        refreshed = ast.parse(output)
        import_at = 0
        if refreshed.body and isinstance(refreshed.body[0], ast.Expr) and isinstance(refreshed.body[0].value, ast.Constant):
            import_at = refreshed.body[0].end_lineno
        for node in refreshed.body:
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                import_at = node.end_lineno
        lines = output.splitlines(keepends=True)
        lines.insert(import_at, "from django.utils.translation import gettext, gettext_lazy\n")
        output = "".join(lines)
        compile(output, str(path), "exec")
        path.write_text(output, encoding="utf-8", newline="")
        edited.append(str(path))
    out = Path("locale/contributions")
    out.mkdir(parents=True, exist_ok=True)
    (out / "python_pending.json").write_text(json.dumps(pending, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "python_locations.json").write_text(json.dumps(locations, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Marked {len(pending)} messages in {len(edited)} Python files.")


if __name__ == "__main__":
    main()
