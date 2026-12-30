"""Locked D8 synthetic identities; generated code never invents source evidence."""


def generated_origin(name, originals):
    """Resolve only observed D8 suffix families to an archived input class."""
    if '$$ExternalSynthetic' in name:
        origin = name.split('$$ExternalSynthetic',1)[0]
    elif name.endswith('$-CC'):
        origin = name[:-4]
    elif name.endswith('-IA'):
        origin = name[:-3]
    else:
        raise ValueError('unsupported D8 generated class: '+name)
    if origin not in originals:
        raise ValueError('D8 generated origin is absent: '+name)
    return origin


def validate_generated(name, detail, original_flags, expected_binding):
    """A desugared interface companion may carry only its original probe binding."""
    if not detail['flags'] & 0x1000:
        raise ValueError('D8 generated class is not synthetic')
    if name.endswith('$-CC'):
        if not original_flags & 0x200 or detail['probe_binding'] not in (None,expected_binding):
            raise ValueError('D8 companion differs from original interface')
    elif detail['probe_code'] is not None:
        raise ValueError('D8 synthetic has an unexpected probe initializer')
