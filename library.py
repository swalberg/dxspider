"""Local settings, starter scripts, and offline command expansion."""
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen


LOCAL = "PA,MD,VA,NC,SC,GA,OH,WV,KY,TN"
NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
TOKEN = re.compile(r"\$(" + NAME.pattern + ")")
SCRIPT_FORMAT = "dxspider-scripts"


def defaults():
    scripts = read_scripts(Path(__file__).with_name("samplescripts.json"))
    return dict(host="w3lpl.net", port=7373, call="", scripts=scripts,
                macros={"LOCALSTATES": LOCAL, "SSBSTATES": "ME,MA,NH,VT,RI,CT,NJ,DE," + LOCAL})


def settings_file():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home()))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "DXSpider Filters" / "settings.json"


def save(config, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        temp = Path(f.name)
        try:
            json.dump(config, f, indent=2)
            f.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def export_scripts(scripts, path):
    """Share saved script text without node settings or personal macro values."""
    save(dict(format=SCRIPT_FORMAT, version=1, scripts=scripts), path)


def read_scripts(path):
    return parse_scripts(path.read_text(encoding="utf-8-sig"))


def fetch_scripts(url):
    address = urlsplit(url)
    if address.scheme not in ("http", "https") or not address.hostname:
        raise ValueError("Enter a complete HTTP or HTTPS URL.")
    with urlopen(url, timeout=10) as response:
        return parse_scripts(response.read().decode("utf-8-sig"))


def parse_scripts(text):
    """Validate the entire exchange file before offering any scripts to import."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("format") != SCRIPT_FORMAT:
        raise ValueError("Choose a DXSpider scripts export file.")
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Unsupported script export version.")
    scripts = data.get("scripts")
    if not isinstance(scripts, dict) or any(
            not isinstance(name, str) or not name.strip() or not isinstance(body, str)
            for name, body in scripts.items()):
        raise ValueError("The export must contain script names and text.")
    return scripts


def expand(script, config):
    values = {"OPERATOR": config["call"], **config["macros"]}
    commands = []
    for number, line in enumerate(script.splitlines(), 1):
        def substitute(match):
            name = match[1]
            if not values.get(name):
                raise ValueError(f"Line {number}: set ${name} before continuing.")
            return values[name]
        command = TOKEN.sub(substitute, line).strip()
        if command:
            if not command.isascii() or not command.isprintable():
                raise ValueError(f"Line {number}: commands must contain printable ASCII text.")
            commands.append(command)
    if not commands:
        raise ValueError("Enter at least one command.")
    return commands
