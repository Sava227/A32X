"""Turn the expanded behaviour leaves into animations, lamps, visibility and clickable controls."""
from __future__ import annotations

import re

from behaviors import Behaviors

KEYEVENT = re.compile(r"'([^']+)'\s*\(>F:KeyEvent\)")


def rpn(code: str) -> str:
    code = ' '.join(str(code or '').split())
    code = KEYEVENT.sub(r'(>K:\1)', code)
    return code.replace('(O:', '(L:').replace('(>O:', '(>L:')


def ident(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9_]', '_', str(name))


def num(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class Controls:
    def __init__(self):
        self.anims: dict[str, dict] = {}     # lower-case clip name -> {id, rpn, speed}
        self.lamps: dict[str, dict] = {}     # id -> {id, rpn}
        self.node_lamp: dict[str, str] = {}  # node name -> lamp id
        self.node_vis: dict[str, str] = {}   # node name -> lamp id (visible when >= 0.5)
        self.commands: dict[str, dict] = {}  # id -> {id, label, down, up, hold}
        self.clicks: dict[str, dict] = {}    # node name -> {kind, ...command ids}

    # ---- helpers
    def anim(self, clip, code: str, length: float = 100.0, lag: float = 0.0, replace: bool = False):
        if not clip or not code:
            return
        key = str(clip).lower()
        if key in self.anims and not replace:
            return
        code = rpn(code)
        if length and abs(length - 100.0) > 1e-6:
            code = f'{code} {100.0 / length:.6g} *'
        speed = lag * 100.0 / length if lag and length and lag < 1000 else 0.0
        self.anims[key] = {'id': ident(clip), 'rpn': code, 'speed': round(speed, 2)}

    def lamp(self, node, code: str, ident_hint: str | None = None):
        code = rpn(code)
        if not node or not code or code == '0':
            return
        name = ident(ident_hint or node)
        self.lamps[name] = {'id': name, 'rpn': code}
        self.node_lamp[str(node)] = name

    def visibility(self, node, code: str):
        code = rpn(code)
        if not node or not code:
            return
        name = 'vis_' + ident(node)
        self.lamps[name] = {'id': name, 'rpn': code}
        self.node_vis[str(node)] = name

    def command(self, name: str, label: str, down: str, up: str = '', hold: str = '') -> str:
        name = ident(name)
        entry = {'id': name, 'label': label, 'down': rpn(down)}
        if up:
            entry['up'] = rpn(up)
        if hold:
            entry['hold'] = rpn(hold)
        self.commands[name] = entry
        return name

    @staticmethod
    def label(node: str) -> str:
        return re.sub(r'^(PUSH|KNOB|SWITCH|LEVER|A32NX)_', '', str(node)).replace('_', ' ').title()

    # ---- leaves
    def guard(self, node: str, clip: str, code: str):
        """Red guard cover: one click flips it."""
        m = re.search(r'\(L:([A-Za-z0-9_]+)[^)]*\)\s*!\s*\(>L:\1', code or '')
        var = f'L:{m.group(1)}' if m else f'L:A32X_GUARD_{ident(node)}'
        flip = code if m else f'({var}) ! (>{var})'
        cmd = self.command(node, self.label(node), flip)
        self.anim(clip, f'({var}) 100 *', 100.0, 600.0, replace=True)
        self.clicks[node] = {'kind': 'button', 'cmd': cmd}

    def push(self, node: str, clip: str, down: str, up: str = '', state: str = ''):
        if not node or not down:
            return
        pressed = f'L:A32X_PRESSED_{ident(clip or node)}'
        cmd = self.command(node, self.label(node), f'1 (>{pressed}) {down}', f'0 (>{pressed}) {up}')
        value = f'({pressed}) 100 *'
        if state:
            value = f'({pressed}) if{{ 100 }} els{{ {rpn(state)} if{{ 100 }} els{{ 0 }} }}'
        self.anim(clip or node, value, 100.0, 800.0)
        self.clicks[node] = {'kind': 'button', 'cmd': cmd}

    def lights(self, node: str, p: dict):
        """Exterior light switches that the base game implements (not in the FBW package)."""
        clip = p.get('ANIM_NAME') or node
        if node.endswith(('LANDL', 'LANDR')):
            n = p.get('SIMVAR_INDEX', '2')
            var = f'L:LIGHTING_LANDING_{n}'
            apply = f'({var}) 0 == if{{ {n} (>K:LANDING_LIGHTS_ON) }} els{{ {n} (>K:LANDING_LIGHTS_OFF) }}'
        elif node.endswith('NOSE'):
            var = 'L:LIGHTING_LANDING_1'
            apply = (f'({var}) 0 == if{{ 1 (>K:LANDING_LIGHTS_ON) }} els{{ 1 (>K:LANDING_LIGHTS_OFF) }} '
                     f'({var}) 2 == if{{ 0 (>K:TAXI_LIGHTS_SET) }} els{{ 1 (>K:TAXI_LIGHTS_SET) }}')
        else:
            var = 'L:LIGHTING_STROBE_0'
            apply = (f'({var}) 0 == if{{ (>K:STROBES_ON) }} ({var}) 2 == if{{ (>K:STROBES_OFF) }} '
                     f'({var}) 1 == if{{ (A:SIM ON GROUND, Bool) if{{ (>K:STROBES_OFF) }} els{{ (>K:STROBES_ON) }} }}')
        self.anim(clip, f'({var}) 50 *', 100.0, 600.0, replace=True)
        inc = self.command(f'{node}_inc', self.label(node) + ' down', f'({var}) 1 + 2 min (>{var}) {apply}')
        dec = self.command(f'{node}_dec', self.label(node) + ' up', f'({var}) 1 - 0 max (>{var}) {apply}')
        self.clicks[node] = {'kind': 'knob', 'inc': dec, 'dec': inc}

    def button(self, p: dict, dummy: bool):
        node = p.get('NODE_ID')
        if not node:
            return
        clip = p.get('ANIM_NAME') or node
        for n in (1, 2, 3, 4):
            code = p.get(f'SEQ{n}_EMISSIVE_CODE')
            if code:
                self.lamp(p.get(f'SEQ{n}_NODE_ID') or f'{node}_SEQ{n}', code)
        if dummy or 'DUMMY_BUTTON' in p:
            return
        hold = p.get('HOLD_SIMVAR')
        down = p.get('LEFT_SINGLE_CODE') or (f'1 (>{hold})' if hold else '')
        up = p.get('LEFT_LEAVE_CODE') or (f'0 (>{hold})' if hold and not p.get('LEFT_SINGLE_CODE') else '')
        if not down:
            return
        pressed = f'L:A32X_PRESSED_{ident(clip)}'
        cmd = self.command(node, self.label(node), f'1 (>{pressed}) {down}', f'0 (>{pressed}) {up}')
        state = p.get('DOWN_STATE_CODE')
        value = f'({pressed}) if{{ 100 }} els{{ {rpn(state)} if{{ 100 }} els{{ 0 }} }}' if state \
            else f'({pressed}) 100 *'
        self.anim(clip, value, 100.0, num(p.get('ANIM_LAG'), 800.0))
        self.clicks[node] = {'kind': 'button', 'cmd': cmd}

    def switch(self, p: dict, states: int):
        node = p.get('NODE_ID')
        if not node:
            return
        var = p.get('SWITCH_POSITION_VAR') or p.get('STATE_VAR_NAME')
        vtype = p.get('SWITCH_POSITION_TYPE') or 'L'
        if var and not var.startswith(('L:', 'A:', 'O:')):
            var = f'{vtype}:{var}'
        codes = {i: p.get(f'CODE_POS_{i}', '') for i in range(states)}
        if not var:
            var = f'L:A32X_SW_{ident(node)}'
        var = var.replace('O:', 'L:')
        store = f'(>{var})' if var.startswith('L:') else ''
        read = f'({var})'
        clip = p.get('ANIM_NAME') or node
        step = 100.0 / max(states - 1, 1)
        tests = [p.get(f'STATE{i}_TEST') for i in range(states)]
        if var.startswith('L:A32X_SW_') and all(tests):
            value = '0'
            for i in range(1, states):
                value = f'{rpn(tests[i])} if{{ {i * step:.6g} }} els{{ {value} }}'
        else:
            value = f'{read} {step:.6g} *'
        if str(p.get('INVERT_ANIM', '')).lower() in ('true', '1'):
            value = f'100 {value} -'
        self.anim(clip, value, 100.0, num(p.get('ANIM_LAG'), 400.0), replace=True)

        if states == 2:
            code = f'{read} 0 > if{{ 0 }} els{{ 1 }} {store}'
            for i, c in codes.items():
                if c:
                    code += f' {read} {i} == if{{ {c} }}'
            cmd = self.command(f'{node}_toggle', self.label(node), code)
            self.clicks[node] = {'kind': 'button', 'cmd': cmd}
            return

        def move(delta: str, limit: str) -> str:
            code = f'{read} {delta} {limit} {store}'
            for i, c in codes.items():
                if c:
                    code += f' {read} {i} == if{{ {c} }}'
            return code

        inc = self.command(f'{node}_inc', self.label(node) + ' +', move('1 +', f'{states - 1} min'))
        dec = self.command(f'{node}_dec', self.label(node) + ' -', move('1 -', '0 max'))
        self.clicks[node] = {'kind': 'knob', 'inc': inc, 'dec': dec}

    def knob(self, p: dict):
        node = p.get('NODE_ID')
        if not node:
            return
        click = {'kind': 'knob'}
        if p.get('ANIM_CODE'):
            self.anim(p.get('ANIM_NAME'), p['ANIM_CODE'], num(p.get('ANIM_LENGTH'), 100.0), replace=True)
        cw = p.get('CLOCKWISE_CODE')
        ccw = p.get('ANTICLOCKWISE_CODE')
        count = num(p.get('COUNT'), 36.0) or 36.0
        turn = f'L:A32X_KNOB_{ident(node)}'
        if cw and ccw:
            click['inc'] = self.command(f'{node}_inc', self.label(node) + ' +',
                                        f'{cw} ({turn}) 1 + {count:g} % (>{turn})')
            click['dec'] = self.command(f'{node}_dec', self.label(node) + ' -',
                                        f'{ccw} ({turn}) {count - 1:g} + {count:g} % (>{turn})')
            clip = p.get('ANIM_NAME_KNOB') or p.get('ANIM_NAME')
            if not p.get('ANIM_SIMVAR') and not p.get('ANIM_CODE'):
                self.anim(clip, f'({turn}) {100.0 / count:.6g} *', replace=True)
        for side in ('PUSH', 'PULL'):
            code = p.get(f'{side}_CODE')
            if code:
                flag = f'L:A32X_{side}_{ident(node)}'
                click[side.lower()] = self.command(f'{node}_{side.lower()}', f'{self.label(node)} {side.lower()}',
                                                   f'1 (>{flag}) {code}', f'0 (>{flag})')
        if 'push' in click or 'pull' in click:
            self.anim(p.get('ANIM_NAME_PUSHPULL'),
                      f'(L:A32X_PUSH_{ident(node)}) if{{ 0 }} els{{ (L:A32X_PULL_{ident(node)}) '
                      f'if{{ 100 }} els{{ 50 }} }}', replace=True)
        if len(click) > 1:
            self.clicks[node] = click

    def collect(self, behaviors: Behaviors, leaves):
        for name, p, context in leaves:
            node = p.get('NODE_ID') or (context[-1][0] if context else None)
            upper = name.upper()
            if 'LIGHT_LANDING' in upper or 'LIGHT_STROBE' in upper:
                if node:
                    self.lights(node, p)
            elif upper == 'ASOBO_GT_SWITCH_CODE':
                if node:
                    self.push(node, p.get('ANIM_NAME'), p.get('LEFT_SINGLE_CODE'), p.get('LEFT_LEAVE_CODE', ''))
                    self.anim(p.get('ANIM_NAME') or node, p.get('ANIM_CODE'), 100.0, 800.0, replace=True)
            elif upper in ('ASOBO_GT_INTERACTION_LEFTSINGLE_LEAVE_CODE', 'ASOBO_GT_INTERACTION_LEFTSINGLE_CODE'):
                if not node:
                    pass
                elif str(node).startswith('LOCK_') or 'GUARD' in str(p.get('LEFT_SINGLE_CODE', '')):
                    base = str(node).replace('_MOUSE', '')
                    self.guard(node, base, p.get('LEFT_SINGLE_CODE', ''))
                else:
                    self.push(node, p.get('ANIM_NAME'), p.get('LEFT_SINGLE_CODE'), p.get('LEFT_LEAVE_CODE', ''))
            elif upper == 'ASOBO_INTERACTION_BASE_TEMPLATE':
                event = p.get('H_EVENT')
                if node and event:
                    self.push(node, p.get('ANIM_NAME'), f'(>H:{event}_PRESSED)', f'(>H:{event}_RELEASED)')
            elif upper == 'ASOBO_GT_MOUSERECT':
                if p.get('CLOCKWISE_CODE'):
                    self.knob({**p, 'NODE_ID': node})
                    if p.get('ANIM_SIMVAR'):
                        self.simvar_anim(p)
                elif p.get('LEFT_SINGLE_CODE'):
                    self.push(node, p.get('ANIM_NAME'), p.get('LEFT_SINGLE_CODE'), p.get('LEFT_LEAVE_CODE', ''))
            elif upper.startswith('ASOBO_GT_PUSH_BUTTON'):
                self.button({**p, 'NODE_ID': node}, dummy=upper.endswith('DUMMY'))
            elif upper == 'ASOBO_GT_SWITCH_DUMMY':
                lock = p.get('LEFT_SINGLE_CODE', '')
                if '#' not in lock:
                    self.button({**p, 'NODE_ID': node, 'DOWN_STATE_CODE': ''}, dummy=False)
            elif upper.startswith('ASOBO_GT_SWITCH_') and upper.endswith('STATES'):
                m = re.search(r'_(\d+)STATES', upper)
                self.switch(p, int(m.group(1)) if m else int(num(p.get('NUM_STATES'), 3)))
            elif upper.startswith('ASOBO_GT_KNOB') or upper == 'ASOBO_GT_INTERACTION_WHEELANDCONTINUOUSLEFT':
                self.knob({**p, 'NODE_ID': node})
                if p.get('ANIM_SIMVAR'):
                    self.simvar_anim(p)
            elif upper == 'ASOBO_GT_ANIM_CODE':
                if '_ButtonAnimVar' in str(p.get('ANIM_CODE', '')):
                    continue
                length = num(p.get('ANIM_LENGTH'), 100.0)
                self.anim(p.get('ANIM_NAME'), p.get('ANIM_CODE'), length, num(p.get('ANIM_LAG'), 0.0))
            elif upper in ('ASOBO_GT_EMISSIVE_GAUGE', 'ASOBO_GT_COMPONENT_EMISSIVE_GAUGE',
                           'ASOBO_GT_MATERIAL_EMISSIVE_CODE'):
                if not str(node or '').startswith('SCREEN'):
                    self.lamp(node, p.get('EMISSIVE_CODE'))
            elif upper == 'ASOBO_GT_VISIBILITY_CODE':
                self.visibility(node, p.get('VISIBILITY_CODE'))
            elif upper == 'ASOBO_LIGHTING_PANEL_EMISSIVE_TEMPLATE':
                pot = p.get('POTENTIOMETER')
                if node and pot:
                    name = f'integral_{ident(pot)}'
                    self.lamps[name] = {'id': name, 'rpn': f'(A:LIGHT POTENTIOMETER:{pot}, Percent over 100) '
                                        f'(L:A32NX_ELEC_AC_1_BUS_IS_POWERED, Bool) *'}
                    self.node_lamp.setdefault(node, name)

    def simvar_anim(self, p: dict):
        unit = p.get('ANIM_SIMVAR_UNITS', 'Percent')
        lo, hi = num(p.get('ANIM_SIMVAR_MIN'), 0), num(p.get('ANIM_SIMVAR_MAX'), 100)
        self.anim(p.get('ANIM_NAME'), f"({p['ANIM_SIMVAR']}, {unit}) {lo:g} - {100 / ((hi - lo) or 1):.6g} *",
                  replace=True)

    def prune(self):
        """Drop entries whose template parameters never resolved, and the clicks that use them."""
        def whole(entry):
            return not any('#' in entry.get(key, '') for key in ('rpn', 'down', 'up', 'hold'))
        for table in (self.commands, self.anims, self.lamps):
            for key in [k for k, v in table.items() if not whole(v)]:
                del table[key]
        for node, click in list(self.clicks.items()):
            for side in ('cmd', 'inc', 'dec', 'push', 'pull'):
                if side in click and click[side] not in self.commands:
                    del click[side]
            if len(click) < 2:
                del self.clicks[node]

    def cockpit_json(self) -> dict:
        anims = {a['id']: a for a in self.anims.values()}
        return {'anims': list(anims.values()), 'lamps': list(self.lamps.values()),
                'commands': list(self.commands.values())}
