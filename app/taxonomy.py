"""Display and filter service labels without changing source evidence."""

_LABELS = (
    'Air Force', 'Marine Corps', 'Joint / Defense agencies', 'Army', 'Space Force',
    'Navy', 'Civilian', 'Intelligence Community', 'State / Local / Education',
    'Joint / DoD', 'Coast Guard / DHS', 'Coast Guard', 'Joint / combatant command',
    'Special operations', 'Unresolved sponsor',
    'Research / government sponsor unconfirmed', 'Legislative / influence',
    'Civilian federal', 'Defense-wide', 'DOE / National laboratories', 'SOF / joint',
    'State / local government', 'Combatant command', 'Defense / Intelligence',
    'Defense intelligence', 'Unspecified',
)
_CANONICAL = {label.casefold(): label for label in _LABELS}


def service_name(value):
    clean = ' '.join(str(value or '').split())
    return _CANONICAL.get(clean.casefold(), clean.title()) if clean else 'Unspecified'
