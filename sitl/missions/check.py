#!/usr/bin/env python3
"""The missions against what the plugins declare: no guest, no model, no network.

    python3 -I sitl/missions/check.py PLUGINS... [--missions DIR]

PLUGINS are folders: a plugin's own (with plugin.yaml), or one that holds several (ivx-hmi's plugins/, a repository
with plugins/ in it). Refused are: what schema.json does not have; an id twice; a tool, an argument or a plugin that
nobody declares; a `never` that no tool can break; a status that such a tool never ends with; and a page that the
plugin's `attention:` does not bring. Then it counts, and names the tools that no mission asks for.
Exit: 0 all fits, 1 not, 2 a folder has no plugin. Needs python3-yaml and python3-jsonschema.
"""
import argparse
import collections
import json
import pathlib
import re
import sys

import jsonschema
import yaml

HERE = pathlib.Path(__file__).resolve().parent
ALWAYS = {"home", "none", "nothing", "settings"}     # words of the screen and the sound that are no plugin's name


def listed(x):
    return x if isinstance(x, list) else [x]


def all_calls(expect):
    """Every call a mission's expect names: a list, or {any_of: [lists]}."""
    c = expect.get("calls", [])
    return [x for one in c["any_of"] for x in one] if isinstance(c, dict) else c


def fits(pattern, value):
    return re.search(pattern, value, re.IGNORECASE) is not None


class UniqueKeys(yaml.SafeLoader):
    """YAML takes the last of two equal keys and says nothing: a mission would lose half of what it expects."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if key.value in seen:
                raise yaml.constructor.ConstructorError(None, None, f"{key.value!r} stands here twice", key.start_mark)
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def load(path):
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, UniqueKeys)


def folders(paths):
    """The plugins' own folders in PATHS; the template, which is no plugin yet, is left out."""
    for path in map(pathlib.Path, paths):
        found = [path] if (path / "plugin.yaml").is_file() else sorted(
            p.parent for form in ("*/plugin.yaml", "plugins/*/plugin.yaml") for p in path.glob(form))
        found = [f for f in found if "@PACKAGE@" not in (f / "plugin.yaml").read_text(encoding="utf-8")]
        if not found:
            raise FileNotFoundError(f"{path}: no plugin.yaml in it, nor one folder down")
        yield from found


class Declared:
    """What the plugins declare, and her own tools (own.yaml)."""

    def __init__(self, paths, own=HERE / "own.yaml"):
        self.plugins, self.tools, self.wrong = {}, {}, []
        for folder in folders(paths):
            manifest = load(folder / "plugin.yaml")
            name = manifest["name"]
            if name in self.plugins:
                self.wrong.append(f"{folder}: a second plugin {name}")
                continue
            view = manifest.get("view") or {}
            nodes = set(self.nodes((view.get("menu") or {}).get("items") or [])) | {v["id"] for v in view.get("views") or []}
            self.plugins[name] = {"nodes": nodes, "attention": manifest.get("attention")}
            declared = folder / "nina" / "tools.yaml"
            if not declared.is_file():
                continue
            nina = load(declared)
            intent = folder / "nina" / "rules" / "intent.yaml"
            verbs = {v["verb"] for v in load(intent)["verbs"]} if intent.is_file() else set()
            for t in nina["tools"]:
                self.tool(name, t["name"], fields=set(t.get("fields") or {}), deed=t["name"].upper() in verbs,
                          sent="sent" in t, state=t["request"] == nina["state"]["request"])
        for t in load(own)["tools"]:
            self.tool(t["of"], t["name"], fields=set(t["fields"]), deed=t.get("deed", True), sent=False, state=False)

    def tool(self, of, name, **what):
        if name in self.tools:
            self.wrong.append(f"{name}: declared by {self.tools[name]['of']} and by {of}")
        self.tools[name] = {"of": of, **what}

    @classmethod
    def nodes(cls, items, above=""):
        for i in items:
            yield above + i["id"]
            yield from cls.nodes(i.get("items") or [], above + i["id"] + "/")

    def page(self, path):
        """Whether an application, or a view of it, has this name."""
        app, _, node = path.partition("/")
        return path in ALWAYS or app in self.plugins and (not node or node in self.plugins[app]["nodes"])

    def attends(self, tool, args):
        """What this deed brings onto the screen by its plugin's word; None: the plugin says nothing of it."""
        of = self.tools[tool]["of"]
        says = (self.plugins.get(of) or {}).get("attention")
        if says is None or not self.tools[tool]["deed"]:
            return None
        if says == "none":
            return "none"
        one = says.get(tool)
        if isinstance(one, dict):
            (field, at), = one.items()
            one = next((node for value, node in at.items() if field in args and fits(str(args[field]), value)), None)
        return "none" if one == "none" else f"{of}/{one}" if one else of


def patterns(x, key=""):
    """Every regular expression of a mission."""
    if isinstance(x, dict):
        for k, v in x.items():
            yield from patterns(v, "args" if key == "args" else k)
    elif isinstance(x, list):
        for v in x:
            yield from patterns(v, key)
    elif isinstance(x, str) and key in ("args", "has", "lacks", "said", "unsaid", "text", "dialled"):
        yield x


def pages(m):
    """Every application or view that a mission names."""
    lines = [s["until"] for s in m["say"] + m.get("setup", {}).get("say", []) if isinstance(s, dict) and "until" in s]
    for part in [m.get("setup", {}), m.get("expect", {}), m.get("cleanup", {}), *lines]:
        for where, keys in (("screen", ("attends", "shows", "left")), ("sound", ("plays",)), ("page", ("of",))):
            yield from (part[where][k] for k in keys if k in part.get(where, {}))
        yield from (n for names in part.get("market", {}).values() for n in names)
        if "item" in part.get("screen", {}):
            yield part["screen"]["item"]["of"]


def faults(m, declared):
    """What one mission (it has the schema's form) says that does not hold of the plugins."""
    expect, tags = m.get("expect", {}), m["tags"]
    for p in patterns({**m, "say": []}):
        try:
            re.compile(p)
        except re.error as e:
            yield f"{p!r} is no regular expression: {e}"
            return
    for path in pages(m):
        if not declared.page(path):
            yield f"{path}: no plugin here has that name or that view"
    for tag in tags:
        if tag.startswith("plugin:") and tag[7:] not in declared.plugins:
            yield f"{tag}: no such plugin here"
    for not_ in listed(m.get("never", [])):
        try:
            if not any(fits(not_["tool"], t) for t in declared.tools):
                yield f"never {not_['tool']!r}: no tool has such a name, so nothing could break it"
        except re.error as e:
            yield f"never {not_['tool']!r}: no regular expression: {e}"
            return
    steps = [s["do"] for s in m["say"] if isinstance(s, dict) and "do" in s]
    if "dials" in expect and not any("dial" in d for d in steps):
        yield "dials: expect.dials wants a dial step"
    if ("web" in expect) != any("web_probe" in d for d in steps):
        yield "web: expect.web and a web_probe step come together"
    if any({"ring", "hang_up", "phone_link"} & set(d) for d in steps) and not m.get("setup", {}).get("phone", {}).get("connected"):
        yield "ring, hang_up, phone_link: setup has to connect the phone"
    if "control" in tags and "never" not in m:
        yield "a control says what must never be called"
    brings = []
    for call in all_calls(expect):
        known = [t for t in listed(call["tool"]) if t in declared.tools]
        yield from (f"{t}: no plugin here declares this tool" for t in listed(call["tool"]) if t not in declared.tools)
        args, status = call.get("args", {}), set(listed(call["status"]))
        for t in known:
            what = declared.tools[t]
            yield from (f"{t}: it has no argument {a!r}" for a in args if a not in what["fields"])
            if what["deed"] and "ok" in status:
                yield f"{t}: a deed never ends with ok"
            if not what["deed"] and status & {"done", "sent", "asked"}:
                yield f"{t}: it only reads, and ends with ok"
            if what["sent"] and "done" in status and "sent" not in status:
                yield f"{t}: its plugin may only have taken it when she is answered: [done, sent]"
            if bool(call.get("or_known")) != what["state"]:
                yield (f"{t}: it reads its plugin's state, which she is told anyway: or_known: true" if what["state"] else
                       f"{t}: or_known, and its answer is not the state that she is told")
            if status & {"done", "sent"} and (to := declared.attends(t, args)) is not None:
                brings.append(to)
            if any(fits(n["tool"], t) for n in listed(m.get("never", []))):
                yield f"{t}: expected, and never to be called"
        if call.get("or_known") and "said" not in expect:
            yield "or_known: then `said` has to tell"
        if call.get("turn", 1) > len(m["say"]):
            yield f"turn {call['turn']} of {len(m['say'])}"
    if brings:
        may = {b for b in brings if b != "none"} or {"none"}
        if (is_ := expect.get("screen", {}).get("attends")) not in may:
            yield f"screen attends {is_}: the deed brings {' or '.join(sorted(may))} (its plugin.yaml, attention)"


def check(paths, missions=HERE):
    """(what is wrong, the missions, what is declared)"""
    declared = Declared(paths)
    form = jsonschema.Draft202012Validator(json.loads((HERE / "schema.json").read_text(encoding="utf-8")))
    wrong, all_, ids = list(declared.wrong), [], {}
    files = sorted(f for f in pathlib.Path(missions).glob("*.yaml") if f.name not in ("own.yaml", "expected-red.yaml"))
    if not files:
        wrong.append(f"{missions}: no missions")
    for file in files:
        try:
            of_file = load(file)
        except yaml.YAMLError as e:
            wrong.append(f"{file.name}: {e}")
            continue
        errors = sorted(form.iter_errors(of_file), key=lambda e: [str(p) for p in e.absolute_path])
        if errors:
            for e in errors:
                at = list(e.absolute_path)
                m = of_file[at[0]] if at else None
                who = m.get("id", at[0]) if isinstance(m, dict) else "the file"
                wrong.append(f"{file.name}: {who}: {'.'.join(map(str, at[1:]))}: {e.message[:300]}")
            continue
        for m in of_file:
            if m["id"] in ids:
                wrong.append(f"{file.name}: {m['id']}: this id is in {ids[m['id']]} already")
            ids[m["id"]] = file.name
            wrong += [f"{file.name}: {m['id']}: {f}" for f in faults(m, declared)]
            all_.append(m)
    return wrong, all_, declared


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plugins", nargs="+")
    ap.add_argument("--missions", default=HERE)
    a = ap.parse_args()
    try:
        wrong, missions, declared = check(a.plugins, a.missions)
    except (FileNotFoundError, KeyError, yaml.YAMLError) as e:
        print(f"not checked: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for w in wrong:
        print(w, file=sys.stderr)
    count = collections.Counter((t[7:], "control" if "control" in m["tags"] else "mission")
                                for m in missions for t in m["tags"] if t.startswith("plugin:"))
    for p in sorted(declared.plugins):
        print(f"{p}: {count[p, 'mission']} missions, {count[p, 'control']} controls")
    asked = {t for m in missions for c in all_calls(m.get("expect", {})) for t in listed(c["tool"])}
    print(f"{len(missions)} missions, {len(declared.tools)} tools; with no mission: {', '.join(sorted(set(declared.tools) - asked)) or 'none'}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
