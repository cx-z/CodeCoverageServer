"""Bounded Kotlin SMAP source identities; unsupported or ambiguous maps fail closed."""

import re
from .android_smap_lines import SmapLines


def kotlin_map(text):
    """Read the primary Kotlin stratum, preserving file IDs and exact line ranges."""
    if not text:
        return {}, {}
    rows = text.splitlines()
    if len(rows) > 100000 or rows[:1] != ["SMAP"]:
        raise ValueError("invalid SMAP")
    files, mapping = {}, SmapLines()
    active, section, index = False, None, 3
    current_file = None
    while index < len(rows):
        row = rows[index]
        index += 1
        if row.startswith("*S "):
            active = row == "*S Kotlin"
            section = None
            continue
        if row == "*E":
            break
        if not active:
            continue
        if row in ("*F", "*L"):
            section = row
            continue
        if row.startswith("*"):
            raise ValueError("unsupported Kotlin SMAP section")
        if section == "*F":
            match = re.fullmatch(r"(\+ )?(\d+) (.+)",row)
            if not match:
                raise ValueError("invalid SMAP file")
            file_id, filename = int(match[2]), match[3]
            path = filename
            if match[1]:
                if index >= len(rows):
                    raise ValueError("truncated SMAP path")
                path = rows[index]
                index += 1
            if file_id in files or not filename or not path:
                raise ValueError("duplicate SMAP file")
            files[file_id] = (filename,path)
        elif section == "*L":
            match = re.fullmatch(r"(\d+)(?:#(\d+))?(?:,(\d+))?:(\d+)(?:,(\d+))?",row)
            if not match:
                raise ValueError("invalid SMAP line")
            start, file_id, count, output, step = match.groups()
            current_file = int(file_id) if file_id is not None else current_file
            if current_file not in files:
                raise ValueError("SMAP line has no file")
            start, count, output, step = int(start),int(count or 1),int(output),int(step or 1)
            if min(start,count,output,step) <= 0 or count * step > 1000000:
                raise ValueError("SMAP range exceeds budget")
            mapping.add(output,start,count,step,current_file)
        else:
            raise ValueError("missing SMAP section")
    return files,mapping.finish()
