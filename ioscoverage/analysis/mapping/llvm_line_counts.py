"""Effective llvm-cov file segments at selected fixed-source coordinates."""


def effective_line_counts(segments, source_lines, wanted):
    """Return (has_hit, has_miss) for measured text on selected physical rows.

    A segment owns the half-open interval until the next segment. Its count is
    already resolved by LLVM, including the count restored at a nested end.
    Gap and uncounted intervals do not measure executable source.
    """
    if not segments or not wanted:
        return {}
    encoded = {}
    previous = (0, 0)
    for segment in segments:
        if not isinstance(segment, list) or len(segment) != 6:
            return {}
        line, column, count, has_count, entry, gap = segment
        if (type(line) is not int or type(column) is not int or type(count) is not int
                or not all(type(flag) is bool for flag in (has_count, entry, gap))
                or not 0 < line <= len(source_lines) or column < 1 or count < 0
                or (line, column) <= previous):
            return {}
        if line != previous[0]:
            source = source_lines[line - 1].encode("utf-8")
            if line in wanted:
                encoded[line] = source
        if column > len(source) + 1:
            return {}
        previous = line, column

    result = {}
    index = 0
    for line in sorted(wanted):
        source = encoded.get(line)
        if source is None:
            source = source_lines[line - 1].encode("utf-8")
        while index + 1 < len(segments) and segments[index + 1][0] < line:
            index += 1
        hit = miss = False
        while index < len(segments) and segments[index][0] <= line:
            start_line, start_column, count, has_count, _, gap = segments[index]
            following = segments[index + 1] if index + 1 < len(segments) else None
            end = following[1] - 1 if following and following[0] == line else len(source)
            start = start_column - 1 if start_line == line else 0
            # Clang can restore the enclosing count at a statement's trailing
            # semicolon. That punctuation alone does not prove a hit.
            if has_count and not gap and end > start and source[start:end].strip(b" \t\r\v\f;"):
                hit |= count > 0
                miss |= count == 0
            if following is None or following[0] > line:
                break
            index += 1
        if hit or miss:
            result[line] = hit, miss
    return result
