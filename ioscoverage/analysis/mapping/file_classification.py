"""Native-runtime coverage excludes known project metadata and resource data files."""

from pathlib import PurePosixPath


NON_INSTRUMENTED_SUFFIXES = frozenset({
    '.md', '.pbxproj', '.strings', '.stringsdict', '.xcstrings',
    '.plist', '.json', '.xcconfig', '.entitlements', '.xcprivacy',
    '.xib', '.storyboard', '.xcscheme', '.xcworkspacedata', '.xcsettings', '.xctestplan', '.xcfilelist',
    '.txt', '.text', '.csv', '.tsv', '.xml', '.yaml', '.yml', '.toml', '.ini',
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.heic', '.avif', '.bmp', '.tif', '.tiff', '.ico', '.icns',
    '.svg', '.pdf', '.html', '.htm', '.css', '.rtf', '.ktx', '.ktx2', '.pvr', '.astc', '.car', '.ttf', '.otf', '.ttc', '.woff', '.woff2',
    '.mp3', '.m4a', '.aac', '.wav', '.aiff', '.caf', '.flac', '.ogg',
    '.mp4', '.mov', '.m4v', '.webm', '.usdz', '.scn', '.sks',
})
NON_INSTRUMENTED_NAMES = frozenset({'Podfile', 'Podfile.lock', 'Package.resolved', 'Cartfile.resolved',
                                        'build.gradle', 'settings.gradle', 'build.gradle.kts', 'settings.gradle.kts',
                                        'gradle.properties', 'gradle-wrapper.properties',
                                        '.gitignore', '.gitattributes', '.gitmodules', '.xccurrentversion'})
LICENSE_NAMES = frozenset({'LICENSE', 'LICENCE', 'COPYING', 'NOTICE', 'COPYRIGHT', 'UNLICENSE'})


def file_fact(path):
    """Recognizes configuration, localization, interface and media/resource data.

    Asset-catalog manifests are JSON. Binary diffs have no changed source lines.
    Executable files (including Swift, JavaScript and Metal) are never excluded
    merely because they live under Resources, a bundle or an asset directory.
    """

    path = PurePosixPath(path)
    model_contents = path.name == 'contents' and any(
        part.endswith(('.xcdatamodel', '.xcmappingmodel')) for part in path.parts[:-1])
    if model_contents or path.suffix.lower() in NON_INSTRUMENTED_SUFFIXES or path.name in NON_INSTRUMENTED_NAMES or path.name.upper() in LICENSE_NAMES:
        return dict(reason='non_instrumented_file_type', proof_kind='file_rule')
    return None


def is_non_instrumented_file(path):
    """Compatibility predicate delegates to the single reason-bearing file policy."""
    return file_fact(path) is not None
