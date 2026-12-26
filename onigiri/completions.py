"""Shell completions, generated from the argument parser so that they never fall behind."""

from __future__ import annotations

import argparse
from collections.abc import Iterator

THEMES = "(onigiri list --json 2>/dev/null | string match -rg '\"slug\": \"([a-z0-9_-]+)\"')"


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, tuple[argparse.ArgumentParser, str]]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {choice.dest: choice.help or "" for choice in action._choices_actions}
            return {name: (sub, helps.get(name, "")) for name, sub in action.choices.items()}
    return {}


def _options(parser: argparse.ArgumentParser) -> Iterator[argparse.Action]:
    for action in parser._actions:
        if action.option_strings and action.help != argparse.SUPPRESS and "--help" not in action.option_strings:
            yield action


def _quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _fish(parser: argparse.ArgumentParser) -> Iterator[str]:
    commands = _subcommands(parser)
    names = " ".join(commands)
    yield "# onigiri completions for fish"
    yield "complete -c onigiri -f"
    top = f"not __fish_seen_subcommand_from {names}"
    for name, (sub, help) in commands.items():
        yield f"complete -c onigiri -n '{top}' -a {name} -d {_quote(help)}"
        here = f"__fish_seen_subcommand_from {name}"
        inner = _subcommands(sub)
        for child, (child_parser, child_help) in inner.items():
            yield f"complete -c onigiri -n '{here}; and not __fish_seen_subcommand_from {' '.join(inner)}' -a {child} -d {_quote(child_help)}"
            yield from _fish_options(child_parser, f"{here}; and __fish_seen_subcommand_from {child}")
        yield from _fish_options(sub, here)


def _fish_options(parser: argparse.ArgumentParser, condition: str) -> Iterator[str]:
    for action in _options(parser):
        flags = " ".join(("-l " + o[2:]) if o.startswith("--") else ("-s " + o[1:]) for o in action.option_strings)
        line = f"complete -c onigiri -n '{condition}' {flags}"
        if action.nargs != 0:
            line += " -r"
            if action.choices:
                line += f" -a {_quote(' '.join(map(str, action.choices)))}"
            elif action.dest in ("theme", "base"):
                line += f' -a "{THEMES}"'
            elif action.metavar == "FILE":
                line += " -F"
        yield line + (f" -d {_quote(action.help)}" if action.help else "")
    for action in parser._actions:
        if not action.option_strings and action.dest == "theme":
            yield f"complete -c onigiri -n '{condition}' -a \"{THEMES}\""
        elif not action.option_strings and action.dest == "file":
            yield f"complete -c onigiri -n '{condition}' -F"


def _words(parser: argparse.ArgumentParser) -> str:
    return " ".join([*_subcommands(parser), *(o for a in _options(parser) for o in a.option_strings if o.startswith("--"))])


def _bash(parser: argparse.ArgumentParser) -> Iterator[str]:
    yield "# onigiri completions for bash"
    yield "_onigiri() {"
    yield '    local cur="${COMP_WORDS[COMP_CWORD]}" words'
    yield '    case "${COMP_WORDS[1]} ${COMP_WORDS[2]}" in'
    for name, (sub, _) in _subcommands(parser).items():
        for child, (child_parser, _) in _subcommands(sub).items():
            yield f"        '{name} {child}') words='{_words(child_parser)}' ;;"
    yield '        *) case "${COMP_WORDS[1]}" in'
    for name, (sub, _) in _subcommands(parser).items():
        yield f"            {name}) words='{_words(sub)}' ;;"
    yield f"            *) words='{_words(parser)}' ;;"
    yield "        esac ;;"
    yield "    esac"
    yield '    [ "$COMP_CWORD" = 1 ] && words=\'' + " ".join(_subcommands(parser)) + "'"
    yield '    COMPREPLY=($(compgen -W "$words" -- "$cur"))'
    yield "}"
    yield "complete -o default -F _onigiri onigiri"


def _zsh(parser: argparse.ArgumentParser) -> Iterator[str]:
    yield "#compdef onigiri"
    yield "autoload -U +X bashcompinit && bashcompinit"
    yield from _bash(parser)


def script(shell: str, parser: argparse.ArgumentParser) -> str:
    return "\n".join({"fish": _fish, "bash": _bash, "zsh": _zsh}[shell](parser))
