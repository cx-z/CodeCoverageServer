"""Conservative JVM lexical proofs for physical lines and source-package ownership."""

from pathlib import PurePosixPath
import re


from ioscoverage.android_materials.jvm_package import JVM_SUFFIXES, _lexical_rows, declared_package


def non_executable_lines(path, source):
    """Prove only lexical trivia and complete package/import directives.

    Declaration/delimiter candidates require a separate completed compiler proof.
    Literals and Kotlin templates never participate in source-only exclusion.
    """
    result = {}
    for number, spelling, opaque, trivia in _lexical_rows(path, source):
        if trivia:
            result[number] = trivia
        elif not opaque and re.fullmatch(
                r'(?:package\s+[\w$]+(?:\.[\w$]+)*|import\s+(?:static\s+)?'
                r'[\w$]+(?:\.[\w$]+)*(?:\.\*)?(?:\s+as\s+[\w$]+)?)\s*;?', spelling):
            result[number] = 'package_or_import_directive'
    return result


def compiler_candidates(path, source):
    """Recognize a deliberately narrow grammar, never declarations with expressions.

    Candidates alone authorize nothing: completed original line inventory and
    JaCoCo counters must also prove the source's measurable mapping complete.
    """
    result = {}
    modifiers = r'(?:(?:public|private|protected|internal|static|final|open|abstract|inline|suspend|override)\s+)*'
    for number, spelling, opaque, trivia in _lexical_rows(path, source):
        if opaque or trivia:
            continue
        if re.fullmatch(r'[{}()\[\];,]+', spelling):
            result[number] = 'compiler_proven_structural_line'
        elif re.fullmatch(modifiers + r'(?:class|interface|object|enum\s+class)\s+[\w$]+\s*\{', spelling):
            result[number] = 'compiler_proven_declaration'
        elif re.fullmatch(modifiers + r'fun\s+[\w$]+\s*\([\w$\s:,?.<>\[\]]*\)\s*(?::\s*[\w$?.<>\[\]]+)?\s*\{', spelling):
            result[number] = 'compiler_proven_declaration'
        elif PurePosixPath(path).suffix == '.java' and re.fullmatch(
                modifiers + r'[\w$<>\[\].]+\s+[\w$]+\s*\([\w$\s,.<>\[\]]*\)\s*\{', spelling):
            result[number] = 'compiler_proven_declaration'
    return result
