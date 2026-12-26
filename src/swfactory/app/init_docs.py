"""The plan's documentation steps: `docs/`, README, CLAUDE.md and the Factory section of AGENTS.md."""

from __future__ import annotations

import re
from pathlib import Path

from swfactory.adapters import agents as agent_providers
from swfactory.adapters import git
from swfactory.app import init_files, init_plan, init_skills, memory

SMALL_REPO_FILES = 30
DOCS_SMALL = ("conventions.md",)
DOCS_NORMAL = ("index.md", "product.md", "architecture.md", "conventions.md", "working-agreements.md",
               "decisions/index.md")


def docs(root: Path, plan: init_plan.Plan) -> None:
    _agents_section(root, plan)
    # A repo that keeps its decisions elsewhere gets no default index, and nothing protected there.
    default_adr = plan.adr_dir == memory.DEFAULT_ADR_DIR
    claude = init_files.read(root, "CLAUDE.md")
    if claude is None:
        plan.write(root, "CLAUDE.md", init_skills.read_template("docs/CLAUDE.md"), "")
    elif "@AGENTS.md" not in claude.splitlines():
        plan.write(root, "CLAUDE.md", claude.rstrip("\n") + "\n\n@AGENTS.md\n", "import AGENTS.md")
    # The repo's own size: files the Factory installs (skills, config, docs) do not count.
    installed = {"AGENTS.md", "CLAUDE.md", "README.md",
                 *(path for p in agent_providers.PROVIDERS for path in p.init_templates),
                 *(f"docs/{doc}" for doc in DOCS_NORMAL)}
    factory_dirs = (".factory/", f"{memory.DEFAULT_ADR_DIR}/",
                    *(f"{base}/factory-" for base in init_skills.SKILL_BASES))
    own = [f for f in git.run(["ls-files"], root).splitlines()
           if f not in installed and not f.startswith(factory_dirs)]
    for doc in DOCS_SMALL if len(own) < SMALL_REPO_FILES else DOCS_NORMAL:
        path = f"docs/{doc}"
        if (default_adr or doc != "decisions/index.md") and init_files.read(root, path) is None:
            plan.write(root, path, init_skills.read_template(path), "")
    old_index = init_files.read(root, init_plan.OLD_DECISIONS_INDEX)
    renaming = default_adr and old_index is not None and init_files.read(root, "docs/decisions/index.md") is None
    for path in _existing_docs(root):
        if path not in plan.writes and not (renaming and path == init_plan.OLD_DECISIONS_INDEX):
            plan.respect.append({"path": path, "reason": "existing documentation is kept and linked"})
    if (init_files.read(root, "README.md") is None and not (root / "README.rst").exists()
            and not (root / "README").exists()):
        plan.write(root, "README.md", init_skills.read_template("docs/README.md"), "")
    if renaming and old_index is not None:
        plan.write(root, "docs/decisions/index.md", old_index.replace("docs/decisions/README.md@1",
                                                                     "docs/decisions/index.md@1"), "")
        for path in ["AGENTS.md", *(p for p in init_files.doc_files(root) if "/" not in p.removeprefix("docs/"))]:
            text = plan.writes.get(path, init_files.read(root, path))
            if text and "decisions/README.md" in text:
                plan.write(root, path, text.replace("decisions/README.md", "decisions/index.md"),
                           "the decisions index is now docs/decisions/index.md")


def _existing_docs(root: Path) -> list[str]:
    return [p for p in init_files.doc_files(root) if (root / p).read_text(encoding="utf-8").strip()]


AGENTS_SECTION = "## Software Factory"
# `[language] artifacts` codes written out in AGENTS.md; any other value is used as written.
LANGUAGE_NAMES = {"ca": "Catalan", "de": "German", "en": "English", "es": "Spanish", "fr": "French",
                  "it": "Italian", "ja": "Japanese", "ko": "Korean", "nl": "Dutch", "pl": "Polish",
                  "pt": "Portuguese", "ru": "Russian", "zh": "Chinese"}
AGENTS_KEY = "AGENTS.md#software-factory"  # its hash in [templates]
# The Factory section of AGENTS.md as older versions installed it: replaced like an untouched file.
PAST_AGENTS_SECTIONS = frozenset({
    "sha256:94cb0a75b1a2bae65ff385032f3819a94fc9779970d1f5a057e4a6d4a3fde8a8",  # 2.0
    "sha256:7dad3f117ff19a39e4517f4e6ccf2874614baeb5fc402a76dc38c47d31665d55",  # during 2.0 development
    "sha256:f5805cf88ee68ff2dd23f7def59327853c635052999f6a6c90af641de31616e1",  # 1.0 and 1.1
    "sha256:100f93f3f4e3c5c124477223bd74991fe849eaba1f73918caef866c3c0c6c4d1",  # before 1.0
    "sha256:7e78452d455d473ec953fed3801fc7ef71f2f1eb0fac64a291c8ed3d3a468ca6",  # before 1.0
})


def _section_span(text: str) -> tuple[int, int] | None:
    """Where the Factory section of AGENTS.md is: from its heading (maybe with more words) to the
    next `## ` heading."""
    match = re.search(rf"^{AGENTS_SECTION}\b[^\n]*$", text, re.MULTILINE)
    if match is None:
        return None
    following = re.search(r"^## ", text[match.end():], re.MULTILINE)
    return match.start(), match.end() + following.start() if following else len(text)


def _section(text: str) -> str | None:
    span = _section_span(text)
    return text[span[0]:span[1]].rstrip() if span else None


def _agents_template(plan: init_plan.Plan) -> str:
    """The AGENTS.md template with the repo's language and decisions folder filled in."""
    language = plan.language.strip()
    name = LANGUAGE_NAMES.get(language.split("-")[0].lower(), language)
    template = init_skills.read_template("docs/AGENTS.md").replace("{language}", name)
    if plan.adr_dir == memory.DEFAULT_ADR_DIR:
        return template
    return template.replace("`docs/decisions/`", f"`{plan.adr_dir}/`").replace(
        " (ADRs; index in `docs/decisions/index.md`)", " (ADRs)")


def _agents_section(root: Path, plan: init_plan.Plan) -> None:
    """Create AGENTS.md, add the Factory section to it, or bring that section up to date when the
    person has not edited it (its recorded hash, or a version an older Factory installed)."""
    template = _agents_template(plan)
    wanted = _section(template)
    assert wanted is not None
    agents = init_files.read(root, "AGENTS.md")
    if agents is None:
        plan.write(root, "AGENTS.md", template, "")
        plan.tracked[AGENTS_KEY] = init_files.sha(wanted)
        return
    span = _section_span(agents)
    if span is None:
        plan.write(root, "AGENTS.md", agents.rstrip("\n") + "\n\n" + wanted + "\n", "add the Factory section")
        plan.tracked[AGENTS_KEY] = init_files.sha(wanted)
        return
    current = agents[span[0]:span[1]].rstrip()
    rest = agents[span[1]:]
    updated = agents[:span[0]] + wanted + ("\n\n" + rest if rest.strip() else "\n")
    if current == wanted or init_files.sha(current) in (plan.recorded.get(AGENTS_KEY), *PAST_AGENTS_SECTIONS):
        plan.write(root, "AGENTS.md", updated, "update the Factory section to the current template")
        plan.tracked[AGENTS_KEY] = init_files.sha(wanted)
    else:
        plan.customized.append({"path": "AGENTS.md", "diff": init_files.diff("AGENTS.md", agents, updated)})
