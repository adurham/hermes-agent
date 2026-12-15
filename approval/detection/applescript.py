"""AppleScript / JXA (``osascript``) classification for the approval gate (#141346).

``osascript`` drives applications the agent never opened. The documents they hold, and the files
Finder can reach, belong to the operator: closing without saving, quitting, deleting, or running a
shell from AppleScript can destroy work the session cannot recreate. In the reported incident smart
approval auto-approved ``close active presentation saving no`` on the user's own unsaved deck.

The check fails closed instead of parsing AppleScript. An ``osascript`` run is flagged when:

* its program text (every ``-e`` argument, a here-string, a heredoc body) contains a verb from
  ``_RISKY_RE`` (close, quit, save, revert, delete, move, keystroke, click, ``do shell script``,
  raw ``«event»`` codes...). The scan is word-based and also reads string literals and comments, so a
  dialog that only *asks* "Quit without saving?" prompts as well. That costs one prompt; missing a
  real close costs the operator's document. The text is also read with AppleScript's own layout
  removed (``¬`` continuations, ``(* *)`` / ``--`` / ``#`` comments), so ``do ¬<newline>shell
  script`` or ``do (* x *) shell script`` reads as the phrase it is; ``osacompile`` programs are
  read the same way;
* the program is JXA (``-l JavaScript``), which can build any method name at run time;
* the program is not visible on the command line: a script file, stdin from a pipe or redirect,
  ``$VAR`` / ``$(...)`` / backtick expansion, or an unquoted heredoc that expands;
* ``osascript`` is run through a carrier (``sh -c``, ``eval``, ``env -S``, ``xargs``, ``ssh``,
  an interpreter's ``os.system``...), so the program cannot be bound to an argv.

A read-only call whose program is a literal ``-e`` argument (``get name of first application
process whose frontmost is true``, ``get the name of every disk``, ``activate``, ``display
notification``) is not flagged and behaves exactly as before.

One ssh hop is read back: the remote shell's own text is on this command line, so a benign,
fully visible program behind it is reported as :data:`OSASCRIPT_LITERAL_WRAPPED_DESCRIPTION`
instead of the unreviewable class. That class is not manual-only, but the gate still refuses to
let one answer cover the next command, and only an operator who names it in
``approvals.smart_judgeable_classes`` lets the guardian LLM judge it. A risky program behind the
same hop keeps the unreviewable description: its APPROVE is still not the owner's consent.

Both manual descriptions are in ``SMART_MANUAL_ONLY_DESCRIPTIONS``: smart mode never asks the
guardian LLM about them, and a human answer covers this one command (no session/always grant).
The visible-behind-one-ssh-hop class is not on that list, but every osascript class stays one
command per answer, and the guardian judges the visible class only when the operator opts in.
"""

import re

from approval.detection.ansi_c import expand_ansi_c_quotes

OSASCRIPT_RISKY_DESCRIPTION = (
    "AppleScript can close or quit apps without saving, delete or move files, "
    "send keystrokes, or run shell commands (osascript)"
)
OSASCRIPT_OPAQUE_DESCRIPTION = (
    "osascript program comes from a script file, pipe, carrier or expansion and cannot be reviewed"
)
OSASCRIPT_LITERAL_WRAPPED_DESCRIPTION = (
    "osascript program is a visible -e argument but another step runs it (ssh or a wrapper), "
    "so the whole effect needs review (osascript)"
)
# Internal marker: a fully visible, benign program read one level down (inside an ssh payload).
# Never returned for a top-level command, so it cannot become a pattern key or an allowlist entry.
_OSASCRIPT_LITERAL_MARK = "osascript:literal-visible"

# Every osascript class, for the gate's "one command only" rule (see approval.gate._ask_human).
_OSASCRIPT_CLASS_DESCRIPTIONS = frozenset({
    OSASCRIPT_RISKY_DESCRIPTION, OSASCRIPT_OPAQUE_DESCRIPTION, OSASCRIPT_LITERAL_WRAPPED_DESCRIPTION,
})

# Verbs whose effect can discard unsaved work, mutate files, synthesize input or escape to a shell.
_RISKY_RE = re.compile(
    r"\b(?:close|quit|delete|erase|trash|move|write|save|revert|empty|keystroke|click|restart|eject|kill)\b"
    r"|\bset\s+(?:the\s+)?(?:(?:every|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth"
    r"|last|front|back|middle|some|-?\d+(?:st|nd|rd|th))\s+)?"
    r"(?:contents|text|value|data|paragraphs?|words?|characters?|attribute\s+runs?)\b"
    r"|\bshut\s*down\b|\blog\s*out\b|\bkey\s*code\b|\bperform\s+action\b|\bdon.?t\s+save\b"
    r"|\bdo\s+(?:shell\s+)?script\b|\b(?:run|load|store)\s+script\b|\bdo\s+javascript\b|\bexecute\b"
    r"|\bopen\s+for\s+access\b|\bset\s+eof\b|\breplacing\b|\bsaving\s+no\b|\bwithout\s+saving\b"
    r"|«",
    re.IGNORECASE,
)
# Commands that run a program taken from their arguments. When their command names osascript
# anywhere (quoted included), the AppleScript cannot be read from this command line.
_CARRIERS = frozenset({
    "sh", "bash", "zsh", "ksh", "dash", "fish", "csh", "tcsh", "ash", "eval", "source", ".",
    "xargs", "parallel", "ssh", "doas", "su", "watch", "script", "launchctl",
    "caffeinate", "arch", "sandbox-exec", "unbuffer", "perl", "ruby", "php", "node", "nodejs",
    "automator",
})
# osascript runs the program; osacompile builds an applet from the same `-e` / `-l` options.
# Value-taking options per program, so an option value is not read as a script-file operand.
_PROGRAMS = {"osascript": ("-l", "-s"), "osacompile": ("-l", "-o", "-r", "-t", "-c")}
_HEREDOC_RE = re.compile(r"<<(?P<dash>-?)[ \t]*(?P<q>['\"]?)(?P<delim>[^\s'\"<>;&|()]+)(?P=q)(?=[\s;&|<>)]|$)")


def _program_name(word: str) -> str:
    """Executable basename of a command word: ``/usr/bin/osascript``, ``o\\sascript`` and
    ``osa''script`` all read ``osascript``. The raw word is split on ``/`` and ``\\`` first (the
    shell reading drops unquoted backslashes, so ``C:\\...\\x.exe`` would fuse into one word); an
    escape inside the name is caught by the plain deobfuscated basename."""
    from approval.detection.patterns import _deobfuscate_shell_word_for_detection as deobfuscate
    names = {deobfuscate(re.split(r"[\\/]", word)[-1]), deobfuscate(word).rsplit("/", 1)[-1]}
    names = {n.strip("\"'").lower().removesuffix(".exe") for n in names}
    return next((n for n in sorted(names) if n in _PROGRAMS), min(names))


def classify_osascript(text: str) -> set[str]:
    """Descriptions that apply to *text*; empty when every ``osascript`` run is a visible,
    read-only program. The raw text, the ``$'...'``-decoded text (``$'\\157sascript'`` runs
    osascript) and each one backslash-newline-joined are read and the findings united: joining is
    how the shell reads ``osa\\<newline>script``, but a quoted heredoc body keeps its bytes, so
    joining there could forge a terminator. A variant only adds findings."""
    readings = {text, expand_ansi_c_quotes(text)}
    return set().union(*(_classify(r) for r in readings | {re.sub(r"\\\r?\n", "", r) for r in readings}))


def _classify(text: str, depth: int = 0) -> set[str]:
    """One reading of :func:`classify_osascript`. A heredoc body is consumed with its command.

    *depth* is 0 for the command the operator is actually running and 1 when re-reading the
    payload of one ssh hop (see :func:`_carried_program_description`); only a nested reading
    reports a benign visible program, as :data:`_OSASCRIPT_LITERAL_MARK`."""
    from approval.detection.patterns import _iter_shell_command_word_spans, _shell_command_segment

    found: set[str] = set()
    if not _mentions_osascript(text):
        return found
    body_span = (-1, -1)  # a heredoc body already read; command words inside it are data
    for start, end, word in _iter_shell_command_word_spans(text):
        if body_span[0] <= start < body_span[1]:
            continue
        name = _program_name(word)
        segment = _shell_command_segment(text, start)
        args = segment[end - start:]
        if name not in _PROGRAMS:
            if _expands(word) and (_mentions_osascript(segment) or word[:1] in ("$", "`")):
                found.add(OSASCRIPT_OPAQUE_DESCRIPTION)  # executable chosen at run time (`X=osascript; $X`)
            elif _mentions_osascript(args) and _runs_its_arguments(name, args):
                # `sh -c "osascript ..."`, `xargs osascript`, `ssh mac 'osascript ...'`
                found.add(_carried_program_description(name, args, depth))
            continue
        program, opaque, jxa, heredoc = _osascript_program(args, _PROGRAMS[name])
        if heredoc is not None:
            delim, quoted, strip_tabs = heredoc
            body, body_span = _heredoc_body(text, start + len(segment), delim, strip_tabs)
            # An unquoted delimiter expands the body. Quote characters there are literal (`don't`
            # opens no quote), so only a backslash keeps a `$` or backtick from expanding.
            opaque = opaque or (not quoted and re.search(r"(?<!\\)(?:\\\\)*[$`]", body) is not None)
            program += "\n" + body
        hidden = opaque or _expands(_mask_redirect_targets(args))
        risky = jxa or bool(_RISKY_RE.search(program) or _RISKY_RE.search(_strip_layout(program)))
        if hidden:
            found.add(OSASCRIPT_OPAQUE_DESCRIPTION)
        if risky:
            found.add(OSASCRIPT_RISKY_DESCRIPTION)
        if depth and not hidden and not risky:
            found.add(_OSASCRIPT_LITERAL_MARK)
    return found


def _carried_program_description(name: str, args: str, depth: int) -> str:
    """Class for an osascript run whose program rides another command's arguments.

    One ssh hop is the carrier whose payload can be read back exactly — the remote shell's own
    text sits on this command line — so a benign, fully visible program behind it is reviewable
    (by a human, and by the guardian LLM when the operator opts that class in with
    ``approvals.smart_judgeable_classes``). Everything else stays unreviewable: any other
    carrier, a second ssh hop, a payload this reader cannot recover, and a payload that itself
    reads as risky or hidden. A risky verb behind a carrier therefore never becomes reviewable —
    it keeps the description it has today.
    """
    if name != "ssh" or depth:
        return OSASCRIPT_OPAQUE_DESCRIPTION
    payload = _ssh_payload(args)
    if not payload:
        return OSASCRIPT_OPAQUE_DESCRIPTION
    inner: set[str] = set()
    for reading in {payload, expand_ansi_c_quotes(payload)}:
        inner |= _classify(reading, depth + 1)
    if OSASCRIPT_OPAQUE_DESCRIPTION in inner or OSASCRIPT_RISKY_DESCRIPTION in inner:
        return OSASCRIPT_OPAQUE_DESCRIPTION
    if _OSASCRIPT_LITERAL_MARK in inner:
        return OSASCRIPT_LITERAL_WRAPPED_DESCRIPTION
    return OSASCRIPT_OPAQUE_DESCRIPTION


# ssh options that take the next word as their value (``-i keyfile``, ``-o BatchMode=yes``).
_SSH_OPTS_WITH_VALUE = frozenset("bcDEeFIiJLlmOopQRSWw")


def _raw_words(text: str) -> list[tuple[int, int, bool]] | None:
    """``(start, end, quoted)`` for every shell word of *text*, or None when quoting is unreadable.

    Raw spans, not decoded values: the caller keeps the original backslashes and quotes so the
    text it hands on is the text the shell would hand on. *quoted* is True when the word carries
    a quote character, which is how a single-quoted ssh payload is told from an unquoted one.
    """
    from approval.detection.parser_budget import _scan_shell

    words: list[tuple[int, int, bool]] = []
    start: int | None = None
    quoted = False
    try:
        for kind, i, j, quote in _scan_shell(text):
            if kind == "char" and quote is None and text[i] in " \t\n":
                if start is not None:
                    words.append((start, i, quoted))
                    start, quoted = None, False
                continue
            if start is None:
                start = i
            if kind == "quote":
                quoted = True
    except Exception:  # health: allow BLE001 -- an unreadable scan is the documented None outcome:
        # the caller then treats the ssh payload as unreviewable rather than failing the gate.
        return None
    if start is not None:
        words.append((start, len(text), quoted))
    return words


def _ssh_payload(args: str) -> str | None:
    """The remote command text of one ssh hop, or None when it cannot be read with confidence.

    Options before the host are skipped (a value-taking option consumes the next word), the host
    is dropped, and the remainder is returned as raw text so the remote shell's own quoting
    survives. A payload that is one quoted word loses exactly that one layer of quoting, because
    the remote shell receives the unquoted content. No host, no remote command, a second hop, or
    an unreadable line all return None: the caller then reports the class as unreviewable.
    """
    words = _raw_words(args)
    if not words:
        return None
    i = 0
    while i < len(words) and args[words[i][0]:words[i][1]].startswith("-"):
        opts = args[words[i][0]:words[i][1]].lstrip("-")
        i += 1
        if len(opts) == 1 and opts in _SSH_OPTS_WITH_VALUE:
            i += 1  # the option's value
    if i >= len(words):
        return None  # no host
    i += 1  # the host
    if i >= len(words):
        return None  # no remote command
    start, end, quoted = words[i]
    payload = args[start:end]
    if quoted and i == len(words) - 1 and len(payload) > 1 and payload[0] in "\"'" and payload[-1] == payload[0]:
        payload = payload[1:-1]
    return payload if payload.strip() else None


def _mentions_osascript(text: str) -> bool:
    """Whether ``osascript`` / ``osacompile`` appears as a word once quote and escape characters are dropped
    (``osa''script``). Part of a longer name (``test_osascript_bridge.py``, ``osascript-notes``)
    does not count: it names a file, not the executable."""
    return _OSASCRIPT_WORD_RE.search(re.sub(r"[\"'\\\\]", "", text)) is not None


_OSASCRIPT_WORD_RE = re.compile(r"(?<![\w.-])osa(?:script|compile)(?![\w-]|\.(?!exe\b)\w)", re.IGNORECASE)
# Outside a block comment: a string literal, a |identifier|, a comment opener, a line comment or `¬`.
_LAYOUT_RE = re.compile(r'"(?:\\.|[^"\\])*"?|\|[^|]*\|?|\(\*|--[^\n]*|#[^\n]*|¬', re.DOTALL)
_BLOCK_RE = re.compile(r"\(\*|\*\)")  # inside a block comment only nesting counts


def _strip_layout(program: str) -> str:
    """*program* with AppleScript layout replaced by spaces: ``¬`` continuations, nested ``(* *)``
    comments and ``--`` / ``#`` line comments. String literals and ``|identifiers|`` are kept and
    skipped, so a ``--`` or ``(*`` inside them cannot swallow the code after them. An unterminated
    comment runs to the end, as AppleScript reads it."""
    pieces: list[str] = []
    i = 0
    while (match := _LAYOUT_RE.search(program, i)) is not None:
        pieces.append(program[i:match.start()])
        token, i = match.group(), match.end()
        if token[0] in "\"|":
            pieces.append(token)
            continue
        pieces.append(" ")
        depth = 1 if token == "(*" else 0
        while depth and (inner := _BLOCK_RE.search(program, i)) is not None:
            depth += 1 if inner.group() == "(*" else -1
            i = inner.end()
        if depth:
            return "".join(pieces)
    pieces.append(program[i:])
    return "".join(pieces)


def _runs_its_arguments(name: str, args: str) -> bool:
    """Whether the command *name* executes a program named in *args* (a carrier)."""
    from approval.detection.patterns import _interpreter_family

    if name == "find":
        return bool(re.search(r"(?:^|\s)-(?:exec|execdir|ok|okdir)\b", args))
    if name == "env":
        return bool(re.search(r"(?:^|\s)(?:-\w*S|--split-string)", args))
    return name in _CARRIERS or _interpreter_family(name) is not None


def _expands(raw: str) -> bool:
    """True when *raw* holds ``$`` or a backtick the shell expands (anything outside single quotes)."""
    from approval.detection.patterns import _scan_shell
    return any(kind != "quote" and quote != "'" and raw[i] in "$`" for kind, i, _, quote in _scan_shell(raw))


def _mask_redirect_targets(args: str) -> str:
    """*args* with each output-redirect target that only expands parameters (``> "$HOME/x"``)
    blanked: where the output goes does not change the program. A target holding ``$(...)`` or a
    backtick runs a command and is kept, as is everything quoted (a ``>`` inside ``-e '...'``)."""
    from approval.detection.patterns import _scan_shell

    steps = [(i, j, quote) for _, i, j, quote in _scan_shell(args)]
    out = list(args)
    k = 0
    while k < len(steps):
        i, _, quote = steps[k]
        k += 1
        if quote is not None or args[i] != ">":
            continue
        while k < len(steps) and steps[k][2] is None and args[steps[k][0]] in ">|&":
            k += 1
        while k < len(steps) and steps[k][2] is None and args[steps[k][0]] in " \t":
            k += 1
        first = k
        while k < len(steps) and not (steps[k][2] is None and args[steps[k][0]] in " \t\n;&|<>()"):
            k += 1
        if first == k:
            continue
        start, end = steps[first][0], steps[k - 1][1]
        word = args[start:end + 1]  # the target ends at an unquoted `(`, so `>$(cmd)` keeps its `$(` only here
        if "$(" not in word and "`" not in word:
            out[start:end] = " " * (end - start)
    return "".join(out)


def _osascript_program(args: str, value_options: tuple[str, ...]) -> tuple[str, bool, bool, tuple[str, bool, bool] | None]:
    """``(program_text, opaque, jxa, heredoc)`` for one osascript / osacompile argv tail (whose
    options in *value_options* take a value), read from the
    shell-decoded words (so ``'-l' JavaScript`` and ``-e'...'`` count like their plain spellings).

    ``program_text`` joins every ``-e`` argument and here-string. ``opaque`` is True when part of the
    program is not on this command line: a script-file operand, ``-`` / no ``-e`` (stdin), a ``<``
    redirect, ``-i`` (interactive), a heredoc whose delimiter cannot be read, or unparseable quoting.
    ``jxa`` is True for any ``-l`` language other than AppleScript. ``heredoc`` is
    ``(delimiter, quoted, strip_tabs)``."""
    from approval.detection.patterns import _scan_shell, _shell_segment_tokens

    tokens = _shell_segment_tokens(args, 0)
    if tokens is None:
        return "", True, False, None
    pieces: list[str] = []
    heredoc = None
    jxa = False
    # shlex loses quoting and splits an fd prefix into an operand; inspect real input operators.
    opaque = any(kind == "char" and quote is None and args[i] == "<"
                 and not args.startswith("<<", i) and args[i - 1:i] != "<"
                 for kind, i, _, quote in _scan_shell(args))
    i = 0
    while i < len(tokens):
        token = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if not token.strip():
            # An escaped newline (`osascript \\`) is a lone token here. Option values were consumed
            # with their option below, so a real `-e ' '` argument never reaches this skip.
            i += 1
            continue
        if token in (">", ">>", ">|", ">&") or ((token.isdigit() or token == "&") and nxt.startswith(">")):
            i += (3 if nxt in ("&", "|") else 2) if token.startswith(">") else 1  # split operator + target
            continue
        if token == "<<<":
            pieces.append(nxt)
            i += 2
            continue
        if token == "<<":
            if heredoc is not None:
                opaque = True  # two bodies: fail closed
            heredoc = _heredoc_operator(args)
            if heredoc is None:
                opaque = True  # a delimiter this reader cannot spell
            # shlex splits `<<-EOF` into `<<`, `-EOF` and `<<- EOF` into `<<`, `-`, `EOF`.
            i += 3 if nxt == "-" else 2
            continue
        if token in ("<", "<>"):
            return " ".join(pieces), True, jxa, heredoc
        if token == "-e" or token in value_options or (token.startswith("-l") and len(token) > 2):
            if token == "-e":
                pieces.append(nxt)
            language = nxt if token == "-l" else token[2:] if token.startswith("-l") else ""
            jxa = jxa or bool(language and language.lower() != "applescript")
            i += 1 if len(token) > 2 else 2
            continue
        if token.startswith("-e") and len(token) > 2:
            pieces.append(token[2:])
        elif not token.startswith("-") and (pieces or heredoc is not None):
            break  # after -e or a heredoc, operands are the program's own argv
        elif token.startswith("-i") or token == "-" or not token.startswith("-"):
            # `-i` reads an interactive session; a first operand is a script file (`-` is stdin).
            return " ".join(pieces), True, jxa, heredoc
        i += 1
    if not pieces and heredoc is None:
        opaque = True  # no -e, no heredoc: the program is read from stdin
    return "\n".join(pieces), opaque, jxa, heredoc


def _heredoc_operator(args: str) -> tuple[str, bool, bool] | None:
    """``(delimiter, quoted, strip_tabs)`` of the first unquoted ``<<`` here-document operator in
    *args*, read from the raw text (shlex cannot tell ``<<-EOF`` from ``<< -EOF``); None when its
    delimiter is not a plain word."""
    from approval.detection.patterns import _scan_shell

    for kind, i, _, quote in _scan_shell(args):
        if kind == "char" and quote is None and args.startswith("<<", i) and not args.startswith("<<<", i) \
                and (i == 0 or args[i - 1] != "<"):
            match = _HEREDOC_RE.match(args, i)
            if match is None:
                return None
            return match.group("delim"), bool(match.group("q")), bool(match.group("dash"))
    return None


def _heredoc_body(text: str, after: int, delim: str, strip_tabs: bool) -> tuple[str, tuple[int, int]]:
    """``(body, (body_start, body_end))`` of the heredoc that starts on the line after *after*.
    The body ends at a line that is exactly *delim* (leading tabs allowed only for ``<<-``), as
    the shell reads it; an unterminated body runs to the end of *text*."""
    newline = text.find("\n", after)
    if newline < 0:
        return "", (len(text), len(text))
    tabs = r"\t*" if strip_tabs else ""
    end = re.compile(rf"^{tabs}{re.escape(delim)}$", re.MULTILINE).search(text, newline + 1)
    if end is None:
        return text[newline + 1:], (newline + 1, len(text))
    return text[newline + 1:end.start()], (newline + 1, end.end())
