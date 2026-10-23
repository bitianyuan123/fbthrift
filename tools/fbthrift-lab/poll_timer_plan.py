#!/usr/bin/env python3
"""Explicit shared timer labels and endpoint contract; no runtime or hardware IO."""
from itertools import product

FIELD = 'shared_poll_timer'
FLAG = 'urma_shared_poll_timer'


def flag_values(argv):
    values = []
    for i, arg in enumerate(argv):
        if arg.startswith('--' + FLAG + '='):
            values.append(arg.partition('=')[2])
        elif arg == '--' + FLAG:
            values.append(argv[i + 1] if i + 1 < len(argv) else None)
    return values


def set_flags(plan):
    for role in ('server', 'client'):
        clean, skip = [], False
        for arg in plan[role]['argv']:
            if skip:
                skip = False
            elif arg == '--' + FLAG:
                skip = True
            elif not arg.startswith('--' + FLAG + '='):
                clean.append(arg)
        plan[role]['argv'] = clean + ['--' + FLAG + '={' + FIELD + '}']
    plan.setdefault('urma_requirements', {})[FIELD] = '{' + FIELD + '}'


def apply(plan, enabled):
    if type(enabled) is not int or enabled not in (0, 1):
        raise ValueError('shared_poll_timer must be integer 0 or 1')
    plan.setdefault('matrix', {}).pop(FIELD, None)
    for case in plan.setdefault('cases', [{}]):
        case[FIELD] = enabled
    set_flags(plan)
    plan['shared_poll_timer_override'] = {'value': enabled, 'roles': ['server', 'client'],
        'scope': 'Explicit case, both expanded endpoint flags, and observed URMA summary requirement.'}


def validate(plan):
    axes = plan.get('matrix', {})
    cases = plan.get('cases', [{}])
    present = FIELD in axes or any(FIELD in c for c in cases)
    if not present:
        # Old plans have no label. If a new flag is used, require a case label
        # so grouping cannot silently merge independent/shared configurations.
        if any(flag_values(plan[r]['argv']) for r in ('server', 'client')):
            raise ValueError('shared_poll_timer endpoint flag requires case/matrix label')
        return
    for case in cases:
        for values in product(*(axes[k] for k in axes)):
            point = {**case, **dict(zip(axes, values))}
            value = point.get(FIELD)
            if type(value) is not int or value not in (0, 1):
                raise ValueError('shared_poll_timer must be integer 0 or 1 in every case')
            variables = {**plan.get('variables', {}), **point}
            requirement = plan.get('urma_requirements', {}).get(FIELD)
            if requirement not in (value, str(value), '{' + FIELD + '}') or type(requirement) is bool:
                raise ValueError('shared_poll_timer requires matching observed URMA requirement')
            for role in ('server', 'client'):
                flags = flag_values(plan[role]['argv'])
                if len(flags) != 1 or flags[0] is None:
                    raise ValueError(role + ': shared_poll_timer requires one explicit endpoint flag')
                try:
                    actual = flags[0].format_map(variables)
                except (ValueError, KeyError):
                    raise ValueError(role + ': unresolved shared_poll_timer endpoint flag') from None
                if actual != str(value):
                    raise ValueError(role + ': shared_poll_timer label differs from endpoint flag')


def inherit(base, plan):
    """Generators replace case lists: carry one explicit base timer setting."""
    values = set(base.get('matrix', {}).get(FIELD, []))
    values.update(c[FIELD] for c in base.get('cases', []) if FIELD in c)
    if not values:
        return
    if len(values) != 1:
        raise ValueError('generated suites require one base shared_poll_timer setting')
    apply(plan, next(iter(values)))
