"""Lightweight deterministic Mermaid syntax gate; Electron full-render is opt-in only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .workspace import HarnessError


MERMAID_FENCE_OPEN = re.compile(r'^[ \t>]*(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>.*)$')
ATX_HEADING = re.compile(r'^[ \t>]*#{1,6}[ \t]+(?P<title>.+?)[ \t#]*$')
MERMAID_CANDIDATE = re.compile(r'(?im)^[ \t>]*(?:`{3,}|~{3,})[ \t]*mermaid\b')

FLOWCHART_HEADER = re.compile(r'^(?:flowchart|flowchart-v2|flowchart-elk|graph)(?:\s+(?P<dir>[A-Za-z]+))?\s*;?\s*$')
FLOWCHART_DIRECTIONS = {'LR', 'RL', 'TD', 'TB', 'BT'}
FLOWCHART_VALID_ARROW = re.compile(
    r'^(?:<-{2,}>|-{2,}>|-{3,}|o-{2,}o|x-{2,}x|-{2,}[ox]'
    r'|<={2,}>|={2,}>|={3,}|o={2,}o|x={2,}x|={2,}[ox]'
    r'|<-\.+->|-\.+->|-\.+-|o-\.+-o|x-\.+-x|-\.+-[ox]'
    r'|~{3,})$'
)
FLOWCHART_INLINE_CLOSERS = {
    '--': re.compile(r'^(?:-{2,}>|-{3,}|-{2,}[ox])$'),
    '==': re.compile(r'^(?:={2,}>|={3,}|={2,}[ox])$'),
    '-.': re.compile(r'^(?:\.+->|\.+-[ox]?)$'),
}
FLOWCHART_OP_RUN = re.compile(r'[<>=~.-]+')
IDENT_CHAR = re.compile(r'[A-Za-z0-9_\u4e00-\u9fff]')
SEQUENCE_KEYWORDS = re.compile(
    r'^(?:participant|actor|create\s+(?:participant|actor)|destroy|box|end|autonumber|'
    r'activate|deactivate|note\b|alt\b|else\b|opt\b|loop\b|par\b|and\b|critical\b|'
    r'option\b|break\b|rect\b|link\b|links\b|properties\b|details\b|title\b|'
    r'accTitle\b|accDescr\b)',
    re.IGNORECASE,
)
SEQUENCE_MESSAGE = re.compile(
    r'^[^:\r\n]+?(?:<<?--?>>?|--?>>|--?>|--?x|--?\))[+-]?\s*[^:\r\n]+?\s*:'
)
KNOWN_HEADERS = (
    'sequenceDiagram',
    'classDiagram-v2',
    'classDiagram',
    'stateDiagram-v2',
    'stateDiagram',
    'erDiagram',
    'gantt',
    'pie',
    'gitGraph',
    'journey',
    'mindmap',
    'timeline',
    'quadrantChart',
    'requirementDiagram',
    'C4Context',
    'C4Container',
    'C4Component',
    'C4Dynamic',
    'C4Deployment',
    'sankey-beta',
    'xychart-beta',
    'block-beta',
    'packet-beta',
    'kanban',
    'architecture-beta',
    'radar-beta',
    'treemap-beta',
    'zenuml',
    'info',
)
HEADER_PATTERNS = [re.compile(rf'^{re.escape(name)}(?:\s|$|;|\{{)') for name in KNOWN_HEADERS]


def renderer_command() -> list[str]:
    """Optional Electron renderer command (only used when ASL_HARNESS_MERMAID_MODE=electron)."""
    if getattr(sys, 'frozen', False):
        executable = Path(sys.executable).resolve().parents[2] / ('MacOS/ASL Workspace' if sys.platform == 'darwin' else 'ASL Workspace.exe')
        return [str(executable), '--validate-mermaid']
    desktop = Path(__file__).resolve().parents[2] / 'desktop'
    binary = 'Electron.app/Contents/MacOS/Electron' if sys.platform == 'darwin' else ('electron.exe' if sys.platform == 'win32' else 'electron')
    runtime = Path(os.environ.get('ELECTRON_OVERRIDE_DIST_PATH') or desktop / 'node_modules/electron/dist')
    executable = runtime / binary
    return [str(executable), str(desktop), '--validate-mermaid']


def _extract_diagrams(file_path: str, text: str) -> list[dict]:
    if file_path.lower().endswith(('.mmd', '.mermaid')):
        return [{'title': file_path, 'source': text, 'line': 1, 'unclosed': False}]

    diagrams: list[dict] = []
    title = '架构'
    in_fence_char: str | None = None
    in_fence_len = 0
    in_mermaid = False
    start_line = 1
    block_title = title
    buffer: list[str] = []

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if in_fence_char is None:
            heading = ATX_HEADING.match(raw_line)
            if heading:
                title = heading.group('title').strip()
                continue
            opened = MERMAID_FENCE_OPEN.match(raw_line)
            if opened:
                fence = opened.group('fence')
                info = opened.group('info').strip()
                lang = info.split()[0].lower() if info else ''
                in_fence_char = fence[0]
                in_fence_len = len(fence)
                if lang == 'mermaid':
                    in_mermaid = True
                    start_line = line_no
                    block_title = title
                    buffer = []
                else:
                    in_mermaid = False
            continue

        stripped_quote = re.sub(r'^[ \t>]*', '', raw_line)
        if (
            stripped_quote
            and set(stripped_quote.rstrip()) == {in_fence_char}
            and len(stripped_quote.rstrip()) >= in_fence_len
        ):
            if in_mermaid:
                diagrams.append({
                    'title': block_title,
                    'source': '\n'.join(buffer),
                    'line': start_line,
                    'unclosed': False,
                })
            in_fence_char = None
            in_fence_len = 0
            in_mermaid = False
            buffer = []
        elif in_mermaid:
            buffer.append(raw_line)

    if in_mermaid:
        diagrams.append({
            'title': block_title,
            'source': '\n'.join(buffer),
            'line': start_line,
            'unclosed': True,
        })
    return diagrams


def _strip_comments_and_frontmatter(source: str) -> tuple[list[tuple[int, str]], str | None]:
    lines = source.splitlines()
    index = 0
    # Skip leading blank lines
    while index < len(lines) and not lines[index].strip():
        index += 1
    # Optional Mermaid YAML frontmatter: --- ... ---
    if index < len(lines) and lines[index].strip() == '---':
        index += 1
        closed = False
        while index < len(lines):
            if lines[index].strip() == '---':
                closed = True
                index += 1
                break
            index += 1
        if not closed:
            return [], 'Parse error on line 1: 未闭合的 Mermaid frontmatter（缺少结束 ---）'

    cleaned: list[tuple[int, str]] = []
    in_directive = False
    directive_start = 1
    for line_no in range(index + 1, len(lines) + 1):
        raw = lines[line_no - 1]
        stripped = raw.strip()
        if not stripped:
            continue
        if in_directive:
            if '}%%' in stripped:
                in_directive = False
            continue
        if stripped.startswith('%%{'):
            if '}%%' not in stripped:
                in_directive = True
                directive_start = line_no
            continue
        if stripped.startswith('%%'):
            # Covers %% asl-layout, %% asl-bind, and ordinary Mermaid comments.
            continue
        cleaned.append((line_no, stripped))
    if in_directive:
        return [], f'Parse error on line {directive_start}: 未闭合的 Mermaid 指令块 %%{{'
    return cleaned, None


def _check_balanced_delimiters(line: str, line_no: int, *, allow_asymmetric_flag: bool = False) -> str | None:
    # Check double quotes balance
    in_quote = False
    escaped = False
    stack: list[str] = []
    matching = {']': '[', ')': '(', '}': '{'}
    openers = {'[', '(', '{'}
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quote:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            i += 1
            continue
        # Skip inline Mermaid pipe edge labels |...| so arbitrary prose punctuation inside labels never false-positives
        if ch == '|':
            end = line.find('|', i + 1)
            if end != -1:
                i = end + 1
                continue
        if ch in openers:
            stack.append(ch)
        elif ch in matching:
            if stack and stack[-1] == matching[ch]:
                stack.pop()
            elif allow_asymmetric_flag and ch == ']':
                # Mermaid asymmetric flag node: id>Label]
                if '>' in line[:i]:
                    i += 1
                    continue
                return f'Parse error on line {line_no}: 多余的闭合符号 {ch!r}'
            else:
                return f'Parse error on line {line_no}: 未匹配的闭合符号 {ch!r}'
        i += 1
    if in_quote:
        return f'Parse error on line {line_no}: 未闭合的双引号'
    if stack:
        return f'Parse error on line {line_no}: 未闭合的括号 {stack[-1]!r}'
    return None


def _strip_quoted_strings(text: str) -> str:
    out: list[str] = []
    in_quote = False
    escaped = False
    for ch in text:
        if in_quote:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_quote = False
            out.append(' ')
        elif ch == '"':
            in_quote = True
            out.append(' ')
        else:
            out.append(ch)
    return ''.join(out)


def _strip_state_label(stmt: str) -> str:
    """Return the structural prefix of a stateDiagram line before any unquoted ':' label."""
    in_quote = False
    escaped = False
    i = 0
    n = len(stmt)
    while i < n:
        ch = stmt[i]
        if in_quote:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            i += 1
            continue
        if ch == ':':
            if stmt[i:i + 3] == ':::':
                i += 3
                continue
            return stmt[:i].rstrip()
        i += 1
    return stmt


def _mask_flowchart_statement(stmt: str, line_no: int) -> tuple[str, str | None]:
    """Replace quoted text, node-label interiors, asymmetric flags, and pipe labels with spaces (preserving offsets)."""
    chars = list(stmt)
    n = len(stmt)
    in_quote = False
    escaped = False
    matching = {']': '[', ')': '(', '}': '{'}
    openers = {'[', '(', '{'}
    stack: list[str] = []
    i = 0
    while i < n:
        ch = stmt[i]
        if in_quote:
            chars[i] = ' '
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_quote = False
            i += 1
            continue
        if ch == '"':
            in_quote = True
            chars[i] = ' '
            i += 1
            continue
        if not stack and ch == '|':
            end = stmt.find('|', i + 1)
            if end == -1:
                return '', f'Parse error on line {line_no}: 未闭合的边标签 |...|'
            for j in range(i, end + 1):
                chars[j] = ' '
            i = end + 1
            continue
        if not stack and ch == '>' and i > 0 and IDENT_CHAR.match(stmt[i - 1]):
            # Mermaid asymmetric flag node: id>Label]
            close_idx = stmt.find(']', i + 1)
            if close_idx != -1:
                for j in range(i, close_idx + 1):
                    chars[j] = ' '
                i = close_idx + 1
                continue
        if ch in openers:
            stack.append(ch)
            chars[i] = ' '
        elif ch in matching:
            if stack and stack[-1] == matching[ch]:
                stack.pop()
            chars[i] = ' '
        elif stack:
            chars[i] = ' '
        i += 1
    return ''.join(chars), None


def _flowchart_operator_tokens(skeleton: str) -> list[tuple[int, int, str]]:
    tokens: list[tuple[int, int, str]] = []
    n = len(skeleton)
    for match in FLOWCHART_OP_RUN.finditer(skeleton):
        start, end = match.start(), match.end()
        raw = match.group(0)
        # Single '-' or '.' flanked by identifier chars belongs to a node ID (e.g. skill-a, v1.0).
        if raw in {'-', '.'} and start > 0 and end < n and IDENT_CHAR.match(skeleton[start - 1]) and IDENT_CHAR.match(skeleton[end]):
            continue
        # Attach optional leading/trailing 'o' or 'x' markers for Mermaid circle/cross arrow heads.
        if start > 0 and skeleton[start - 1] in {'o', 'x'} and raw.startswith(('--', '==', '-.-')):
            if start - 1 == 0 or not IDENT_CHAR.match(skeleton[start - 2]):
                start -= 1
        if end < n and skeleton[end] in {'o', 'x'} and raw.endswith(('--', '==', '.-')):
            if end + 1 == n or not IDENT_CHAR.match(skeleton[end + 1]):
                end += 1
        tokens.append((start, end, skeleton[start:end]))
    return tokens


def _validate_flowchart_arrows(stmt: str, line_no: int) -> str | None:
    skeleton, err = _mask_flowchart_statement(stmt, line_no)
    if err:
        return err
    tokens = _flowchart_operator_tokens(skeleton)
    spans: list[tuple[int, int]] = []
    idx = 0
    while idx < len(tokens):
        start, end, tok = tokens[idx]
        if tok in FLOWCHART_INLINE_CLOSERS:
            closer_re = FLOWCHART_INLINE_CLOSERS[tok]
            # Look ahead for matching inline-label closing arrow (allowing single '-' or '.' punctuation in prose).
            found_closer = None
            probe = idx + 1
            while probe < len(tokens):
                p_start, p_end, p_tok = tokens[probe]
                if closer_re.fullmatch(p_tok):
                    found_closer = probe
                    break
                if p_tok in {'-', '.'}:
                    probe += 1
                    continue
                return f'Parse error on line {line_no}: 无效的连线箭头 {p_tok!r}'
            if found_closer is None:
                return f'Parse error on line {line_no}: 无效的连线箭头 {tok!r}'
            spans.append((start, tokens[found_closer][1]))
            idx = found_closer + 1
            continue
        if FLOWCHART_VALID_ARROW.fullmatch(tok):
            spans.append((start, end))
            idx += 1
            continue
        return f'Parse error on line {line_no}: 无效的连线箭头 {tok!r}'

    for span_start, span_end in spans:
        if not stmt[:span_start].strip():
            return f'Parse error on line {line_no}: 连线缺少起点节点'
        after = stmt[span_end:].lstrip()
        if after.startswith('|'):
            pipe_end = after.find('|', 1)
            if pipe_end == -1:
                return f'Parse error on line {line_no}: 未闭合的边标签 |...|'
            after = after[pipe_end + 1:].lstrip()
        if not after:
            return f'Parse error on line {line_no}: 连线缺少终点节点'
        if after[0] in '[{(':
            return f'Parse error on line {line_no}: 连线目标缺少节点标识，遇到 {after[0]!r}'
    return None


def _validate_flowchart(body: list[tuple[int, str]]) -> str | None:
    subgraph_depth = 0
    for line_no, line in body:
        if re.match(r'^subgraph\b', line):
            subgraph_depth += 1
            err = _check_balanced_delimiters(line, line_no, allow_asymmetric_flag=True)
            if err:
                return err
            continue
        if re.match(r'^end\s*;?\s*$', line):
            subgraph_depth -= 1
            if subgraph_depth < 0:
                return f"Parse error on line {line_no}: 多余的 'end'（缺少对应的 subgraph）"
            continue
        if re.match(r'^(?:style|classDef|class|click|linkStyle|direction|accTitle|accDescr)\b', line):
            continue
        # Remove trailing semicolon
        stmt = line.rstrip(';').strip()
        if not stmt:
            continue
        err = _check_balanced_delimiters(stmt, line_no, allow_asymmetric_flag=True)
        if err:
            return err
        err = _validate_flowchart_arrows(stmt, line_no)
        if err:
            return err
    if subgraph_depth != 0:
        return "Parse error: 未闭合的 'subgraph' 块（缺少 end）"
    return None


def _validate_sequence(body: list[tuple[int, str]]) -> str | None:
    block_depth = 0
    for line_no, line in body:
        lower = line.lower()
        if re.match(r'^(?:alt|opt|loop|par|critical|break|rect|box)\b', lower):
            block_depth += 1
            continue
        if re.match(r'^(?:else|and|option)\b', lower):
            if block_depth <= 0:
                return f'Parse error on line {line_no}: 块分支关键字缺少外层控制块'
            continue
        if re.match(r'^end\s*;?\s*$', lower):
            block_depth -= 1
            if block_depth < 0:
                return f"Parse error on line {line_no}: 多余的 'end'"
            continue
        if SEQUENCE_KEYWORDS.match(line):
            continue
        if SEQUENCE_MESSAGE.match(line):
            continue
        return f'Parse error on line {line_no}: 无效的 sequenceDiagram 语句：{line[:80]}'
    if block_depth != 0:
        return "Parse error: sequenceDiagram 控制块未闭合（缺少 end）"
    return None


def _validate_mermaid_source(source: str, *, unclosed: bool = False) -> str | None:
    if unclosed:
        return 'Parse error: 未闭合的 mermaid 代码块（缺少结束围栏）'
    lines, error = _strip_comments_and_frontmatter(source)
    if error:
        return error
    if not lines:
        return 'Parse error: 空的 Mermaid 图表'

    header_line_no, header = lines[0]
    body = lines[1:]

    flow_match = FLOWCHART_HEADER.match(header)
    if flow_match:
        direction = flow_match.group('dir')
        if direction and direction not in FLOWCHART_DIRECTIONS:
            return f'Parse error on line {header_line_no}: 无效的 flowchart 方向 {direction!r}（仅支持 LR/RL/TD/TB/BT）'
        return _validate_flowchart(body)

    if re.match(r'^sequenceDiagram\s*;?\s*$', header):
        return _validate_sequence(body)

    matched_header = None
    for name, pattern in zip(KNOWN_HEADERS, HEADER_PATTERNS):
        if pattern.match(header):
            matched_header = name
            break
    if matched_header is None:
        return f'Parse error on line {header_line_no}: No diagram type detected ({header[:60]})'

    if matched_header == 'mindmap':
        if not body:
            return f'Parse error on line {header_line_no}: mindmap 缺少根节点'
        for line_no, line in body:
            if line.count('"') % 2 != 0:
                return f'Parse error on line {line_no}: 未闭合的双引号'
        return None

    if matched_header in {'stateDiagram', 'stateDiagram-v2'}:
        brace_depth = 0
        for line_no, line in body:
            stmt = line.rstrip(';').strip()
            if not stmt:
                continue
            head = _strip_state_label(stmt)
            if head.endswith('-->'):
                return f'Parse error on line {line_no}: 状态转移缺少目标状态'
            if re.search(r'-->\s*[\[\{\(]', head) and not re.search(r'-->\s*\[\*\]', head):
                return f'Parse error on line {line_no}: 状态转移目标语法无效'
            structural = _strip_quoted_strings(head)
            brace_depth += structural.count('{') - structural.count('}')
            if brace_depth < 0:
                return f"Parse error on line {line_no}: 多余的 '}}'"
        if brace_depth != 0:
            return "Parse error: stateDiagram 复合状态块未闭合（缺少 '}'）"
        return None

    # Generic structural sanity check for remaining Mermaid diagram types (classDiagram, erDiagram, xychart-beta, etc.)
    brace_depth = 0
    for line_no, line in body:
        # Ignore quotes inside %% comments already stripped; check balanced braces for block-based diagrams
        brace_depth += line.count('{') - line.count('}')
        if brace_depth < 0:
            return f"Parse error on line {line_no}: 多余的 '}}'"
    if brace_depth != 0:
        return f"Parse error: {matched_header} 块未闭合（缺少 '}}'）"
    return None


def _validate_documents_syntax(pending: list[dict]) -> dict:
    errors: list[dict] = []
    count = 0
    for document in pending:
        diagrams = _extract_diagrams(document['file'], document['text'])
        for index, diagram in enumerate(diagrams, start=1):
            count += 1
            message = _validate_mermaid_source(diagram['source'], unclosed=diagram['unclosed'])
            if message:
                errors.append({
                    'file': document['file'],
                    'diagram': index,
                    'title': diagram['title'],
                    'line': diagram['line'],
                    'message': message,
                    'action': '修正 Mermaid 原文，重新提交；不要绕过校验。',
                })
    return {'ok': not errors, 'rendered': 0, 'validated': count - len(errors), 'mode': 'syntax', 'errors': errors}


def _validate_documents_electron(pending: list[dict]) -> dict:
    command = renderer_command()
    executable = Path(command[0])
    if not executable.is_file():
        raise HarnessError('MERMAID_RENDERER_UNAVAILABLE', '需要随 App 提供的 Mermaid 渲染器才能验收。保留草稿，请使用当前 ASL App 附带的核心重新提交，不要跳过校验。')
    # The renderer is independent of a host's Node preload/debug hooks.
    environment = {k: v for k, v in os.environ.items() if k.upper() not in {'ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS'}}
    try:
        # Windows GUI executables do not reliably expose stdin. Use one private temporary input.
        with tempfile.TemporaryDirectory(prefix='asl-mermaid-') as temporary:
            input_file = Path(temporary) / 'diagrams.json'
            input_file.write_text(json.dumps(pending, ensure_ascii=False), encoding='utf-8')
            result = subprocess.run([*command, str(input_file)], capture_output=True,
                                    text=True, encoding='utf-8', errors='replace', timeout=55, env=environment,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as failure:
        raise HarnessError('MERMAID_RENDERER_UNAVAILABLE', f'Mermaid 渲染验收未完成，原文未写入；请重试：{failure}') from failure
    try:
        report = json.loads(result.stdout.strip())
        if not isinstance(report, dict):
            raise ValueError('Renderer report is not an object')
    except ValueError as cause:
        failure = HarnessError('MERMAID_RENDERER_UNAVAILABLE', '图示校验程序未能正常运行，内容未保存。请保留草稿，用正式安装版重试；如果仍失败，请检查程序目录权限。')
        failure.details = [{'executable': str(executable), 'exitCode': result.returncode,
                            'exitCodeHex': f'0x{result.returncode & 0xffffffff:08X}',
                            'stderr': result.stderr.strip()[:2000], 'message': str(cause),
                            'action': '使用正式安装版随附核心重新验收；检查运行目录权限，不要修改图或绕过校验。'}]
        raise failure from cause
    if 'rendered' not in report:
        raise HarnessError('MERMAID_RENDERER_UNAVAILABLE', '渲染器未完成检查；保留草稿后重试：' + str(report.get('errors')))
    if result.returncode or not report.get('ok'):
        errors = report.get('errors') or [{'file': pending[0]['file'], 'message': '渲染器未返回成功'}]
        _raise_mermaid_failed(pending, errors)
    report.setdefault('validated', report['rendered'])
    report.setdefault('mode', 'electron')
    return report


def _raise_mermaid_failed(pending: list[dict], errors: list[dict]) -> None:
    message = '\n'.join(
        f"{e.get('file', pending[0]['file'])} · 第 {e.get('diagram', 1)} 张图 · 代码块起始行 {e.get('line', '?')}：{e['message']}"
        for e in errors
    )
    failure = HarnessError('MERMAID_RENDER_FAILED', message + '\n请修正 Mermaid 原文后重新提交，原有有效文件未被覆盖。')
    failure.details = errors
    raise failure


def validate_documents(documents: list[dict], *, mode: str | None = None) -> dict:
    selected = (mode or os.environ.get('ASL_HARNESS_MERMAID_MODE', 'syntax')).strip().lower()
    pending = [
        d for d in documents
        if d['file'].lower().endswith(('.mmd', '.mermaid')) or MERMAID_CANDIDATE.search(d['text'])
    ]
    if not pending:
        return {'ok': True, 'rendered': 0, 'validated': 0, 'mode': selected, 'errors': []}
    if len(pending) > 256:
        raise HarnessError('MERMAID_DOCUMENT_TOO_LARGE', '一次最多检查 256 个含图文档，请拆分后重新提交')
    for document in pending:
        if len(document['text'].encode('utf-8')) > 1024 * 1024:
            raise HarnessError('MERMAID_DOCUMENT_TOO_LARGE', f"含图文档超过 1 MB，请拆分后重新提交：{document['file']}")

    if selected == 'electron':
        return _validate_documents_electron(pending)

    report = _validate_documents_syntax(pending)
    if not report['ok']:
        _raise_mermaid_failed(pending, report['errors'])
    return report


def validate_packages(packages, *, file_roots: dict[Path, str] | None = None, mode: str | None = None) -> dict:
    from .fs_filter import ignore_generated
    documents = []
    for package in packages:
        for directory, dirs, files in os.walk(package, followlinks=False):
            ignored = ignore_generated(directory, dirs + files)
            dirs[:] = [d for d in dirs if d not in ignored and not Path(directory, d).is_symlink()]
            for name in files:
                file = Path(directory, name)
                if name in ignored or file.suffix.lower() not in {'.md', '.mmd', '.mermaid'} or file.is_symlink():
                    continue
                label = (file_roots or {}).get(package)
                documents.append({'file': f'{label}/{file.relative_to(package).as_posix()}' if label else str(file),
                                  'text': file.read_text(encoding='utf-8')})
    return validate_documents(documents, mode=mode)
