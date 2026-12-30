"""Conservative JVM lexical proofs for physical lines and source-package ownership."""

from pathlib import PurePosixPath
import re


JVM_SUFFIXES = frozenset({'.java', '.kt'})


def _lexical_rows(path, source, *, java_unicode_translated=False):
    """Keep literals/templates opaque; never infer declarations from missing bytecode.

    Java Unicode escapes run before tokenization and can introduce comments or
    line terminators. Leave such files unclassified rather than lexing their
    untranslated spelling. Kotlin template expressions own nested code frames,
    so quotes and comments inside an expression cannot terminate its string.
    Only package ownership passes pretranslated Java input; physical-line
    classifiers retain the default rejection of original escape-bearing files.
    """
    suffix = PurePosixPath(path).suffix
    if suffix not in JVM_SUFFIXES or (suffix == '.java' and '\\u' in source and not java_unicode_translated):
        return []
    kotlin = suffix == '.kt'
    stack = [['code', 0]]
    result = []
    # Java recognizes only CR, LF and CRLF, including those created by escapes.
    rows = re.split(r'\r\n|\r|\n', source) if java_unicode_translated else source.splitlines()
    for number, row in enumerate(rows, 1):
        # Even an empty row inside a literal/template is payload, not whitespace.
        code = any(frame[0] in ('string', 'template') for frame in stack)
        comment = stack[-1][0] == 'comment'
        spelling = []
        opaque = code
        offset = 0
        while offset < len(row):
            kind, value = stack[-1]
            char = row[offset]
            pair = row[offset:offset + 2]
            if kind == 'comment':
                comment = True
                if pair == '*/':
                    stack[-1][1] -= 1
                    if not stack[-1][1]:
                        stack.pop()
                    offset += 2
                elif kotlin and pair == '/*':
                    stack[-1][1] += 1
                    offset += 2
                else:
                    offset += 1
            elif kind == 'string':
                opaque = True
                code = True
                if kotlin and value != "'" and value != '`' and pair == '${':
                    stack.append(['template', 1])
                    offset += 2
                elif row.startswith(value, offset):
                    stack.pop()
                    offset += len(value)
                elif char == '\\' and value != '`' and (value != '"""' or not kotlin):
                    offset += 2
                else:
                    offset += 1
            elif pair == '//':
                comment = True
                break
            elif pair == '/*':
                comment = True
                spelling.append(' ')
                stack.append(['comment', 1])
                offset += 2
            elif char in ('"', "'") or (kotlin and char == '`'):
                opaque = True
                code = True
                delimiter = '"""' if row.startswith('"""', offset) else char
                stack.append(['string', delimiter])
                offset += len(delimiter)
            else:
                spelling.append(char)
                code = code or not char.isspace()
                if kind == 'template':
                    if char == '{':
                        stack[-1][1] += 1
                    elif char == '}':
                        stack[-1][1] -= 1
                        if not stack[-1][1]:
                            stack.pop()
                offset += 1
        result.append((number, ''.join(spelling).strip(), opaque,
                       None if code else 'comment_only_source_line' if comment else 'blank_source_line'))
    return result


def _translate_java_unicode(source):
    """Apply JLS 3.3 once, tracking eligible backslashes and escape-produced input.

    Translation precedes comments/literals. A translated backslash is not
    rescanned, but makes the next raw backslash eligible regardless of parity.
    Malformed eligible escapes are errors even in comments; ineligible spellings
    stay untouched. This logical input never authorizes physical-line exclusions.
    """
    if '\\u' not in source:
        return source
    result = []
    position = backslashes = 0
    previous_escape = False
    while position < len(source):
        char = source[position]
        escaped = False
        position += 1
        if char == '\\' and (previous_escape or backslashes % 2 == 0):
            if position < len(source) and source[position] == 'u':
                while position < len(source) and source[position] == 'u':
                    position += 1
                digits = source[position:position + 4]
                if len(digits) != 4 or any(c not in '0123456789abcdefABCDEF' for c in digits):
                    raise ValueError('malformed Java Unicode escape')
                char = chr(int(digits,16))
                position += 4
                escaped = True
        result.append(char)
        backslashes = backslashes + 1 if char == '\\' else 0
        previous_escape = escaped
    return ''.join(result)


def declared_package(path, source):
    """Read source ownership from lexical code, never folders, comments or strings.

    Return None for an unsupported/ambiguous declaration and an empty string for
    the default package. Java package ownership uses logical input translated
    before lexing; the separate physical-line classifiers stay conservative.
    """
    java = PurePosixPath(path).suffix == '.java'
    if java:
        try:
            source = _translate_java_unicode(source)
        except ValueError:
            return None
    rows = _lexical_rows(path, source, java_unicode_translated=java)
    if not rows and source.strip():
        return None
    package = ''
    found = False
    identifier = r'[^\W\d][\w$]*|\$[\w$]*'
    qualified = rf'(?:{identifier})(?:\s*\.\s*(?:{identifier}))*'
    for offset, (_, spelling, opaque, _) in enumerate(rows):
        if not re.search(r'\bpackage\b', spelling):
            continue
        if found or opaque or not re.match(r'package\b', spelling):
            return None
        declaration = spelling
        if PurePosixPath(path).suffix == '.java':
            for _, tail, tail_opaque, _ in rows[offset + 1:]:
                if ';' in declaration:
                    break
                if tail_opaque:
                    return None
                declaration += ' ' + tail
            if ';' not in declaration:
                return None
        header = declaration.split(';', 1)[0]
        match = re.fullmatch(rf'package\s+({qualified})\s*', header)
        if not match:
            return None
        package = re.sub(r'\s+', '', match[1])
        found = True
    return package
