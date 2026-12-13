"""Expand FlyByWire's MSFS model behaviour XML into leaf template calls.

Only the FlyByWire templates are expanded; calls to Asobo base-game templates (not part of the
package) are returned as "leaves" with their resolved parameters and component context.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

PARAM = re.compile(r'#([A-Za-z0-9_]+)#')


class Behaviors:
    def __init__(self, package: Path):
        self.package = package
        self.templates: dict[str, ET.Element] = {}
        self.leaves: list[tuple[str, dict, list]] = []
        self.loaded: set[Path] = set()

    def parse(self, path: Path) -> ET.Element:
        text = path.read_text(encoding='utf-8-sig', errors='replace')
        text = re.sub(r'<\?xml[^>]*\?>', '', text)
        text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
        text = re.sub(r'&(?!(amp|lt|gt|quot|apos|#\d+);)', '&amp;', text)
        return ET.fromstring(f'<root>{text}</root>')

    def load(self, path: Path) -> None:
        path = path.resolve()
        if path in self.loaded or not path.is_file():
            return
        self.loaded.add(path)
        root = self.parse(path)
        for t in root.iter('Template'):
            self.templates[t.get('Name')] = t
        for inc in root.iter('Include'):
            rel = inc.get('RelativeFile') or inc.get('ModelBehaviorFile') or inc.get('Path')
            if not rel:
                continue
            rel = rel.replace('\\', '/')
            for base in (path.parent, self.package / 'ModelBehaviorDefs'):
                if (base / rel).is_file():
                    self.load(base / rel)
                    break

    # ---- expansion
    @staticmethod
    def subst(text: str, params: dict) -> str:
        for _ in range(8):
            new = PARAM.sub(lambda m: str(params.get(m.group(1).upper(), m.group(0))), text)
            if new == text:
                break
            text = new
        return text

    def condition(self, el: ET.Element, params: dict) -> list:
        """Children selected by a <Condition> element."""
        name = (el.get('Check') or el.get('Valid') or el.get('NotEmpty') or el.get('Param') or '').upper()
        value = params.get(name)
        ok = value is not None
        if ok and (el.get('NotEmpty') or el.get('Valid')):
            ok = str(value).strip() != ''
        match = el.get('Match')
        if match is not None:
            ok = value is not None and str(value).strip() == self.subst(match, params)
        branches = {c.tag.lower(): c for c in el}
        if 'true' in branches or 'false' in branches:
            branch = branches.get('true' if ok else 'false')
            return list(branch) if branch is not None else []
        return list(el) if ok else []

    def read_params(self, elements, params: dict, into: dict, override: bool) -> None:
        for el in elements:
            if el.tag == 'Condition':
                self.read_params(self.condition(el, {**params, **into}), params, into, override)
                continue
            if el.tag == 'Switch':
                value = str({**params, **into}.get((el.get('Param') or '').upper(), '')).strip()
                chosen = None
                for case in el:
                    if case.tag == 'Case' and case.get('Value') == value:
                        chosen = case
                    elif case.tag == 'Default' and chosen is None:
                        chosen = case
                if chosen is not None:
                    self.read_params(list(chosen), params, into, override)
                continue
            key = el.tag.upper()
            if not override and key in params:
                continue
            into[key] = self.subst((el.text or '').strip(), {**params, **into})

    def expand(self, elements, params: dict, context: list, depth: int = 0) -> None:
        if depth > 40:
            return
        params = dict(params)
        for el in elements:
            tag = el.tag
            if tag == 'Template':
                continue
            if tag == 'Component':
                node = el.get('Node')
                ident = self.subst(node or el.get('ID') or '', params)
                self.expand(list(el), params, context + [(ident, bool(node))], depth + 1)
            elif tag == 'UseTemplate':
                self.use(el, params, context, depth)
            elif tag in ('DefaultTemplateParameters',):
                self.read_params(list(el), params, params, False)
            elif tag in ('OverrideTemplateParameters',):
                self.read_params(list(el), params, params, True)
            elif tag == 'Parameters':
                override = el.get('Type') == 'Override'
                self.read_params(list(el), params, params, override)
            elif tag == 'Condition':
                self.expand(self.condition(el, params), params, context, depth + 1)
            elif len(el):
                self.expand(list(el), params, context, depth + 1)

    def use(self, el: ET.Element, params: dict, context: list, depth: int) -> None:
        name = self.subst(el.get('Name', ''), params)
        call = dict(params)
        local: dict = {}
        self.read_params(list(el), call, local, True)
        call.update(local)
        self.invoke(name, call, context, depth)

    def invoke(self, name: str, call: dict, context: list, depth: int) -> None:
        template = self.templates.get(name)
        if template is not None:
            self.expand(list(template), call, context, depth + 1)
        elif name == 'ASOBO_GT_Helper_Suffix_ID_Appender' and call.get('TEMPLATE_TO_CALL'):
            suffix = f"_{call['ID']}" if str(call.get('ID', '')).strip() else ''
            self.invoke(call['TEMPLATE_TO_CALL'], {**call, 'SUFFIX_ID': suffix}, context, depth + 1)
        elif name == 'ASOBO_GT_Helper_Recursive_ID' and call.get('EXIT_TEMPLATE'):
            try:
                first, last = int(call.get('FIRST_ID', 1)), int(call.get('MAX_ID', 1))
            except ValueError:
                return
            for i in range(first, last + 1):
                each = dict(call)
                if call.get('PARAM1'):
                    each[call['PARAM1'].upper()] = str(i)
                if call.get('PARAM2') and call.get('PARAM2_PREFIX') is not None:
                    key = f"{call['PARAM2_PREFIX']}{i}{call.get('PARAM2_SUFFIX', '')}"
                    each[call['PARAM2'].upper()] = call.get(key.upper(), '')
                self.invoke(call['EXIT_TEMPLATE'], each, context, depth + 1)
        else:
            resolved = {k: self.subst(v, call) if isinstance(v, str) and '#' in v else v for k, v in call.items()}
            self.leaves.append((name, resolved, context))

    def run(self, model_xml: Path) -> list:
        root = self.parse(model_xml)
        self.load(model_xml)
        start = root.find('.//Behaviors')
        self.expand(list(start) if start is not None else list(root), {}, [])
        return self.leaves
