import { chromium } from '@playwright/test';

let raw = '';
for await (const chunk of process.stdin) raw += chunk;
const { html, selector, changes, style_rules = [], width } = JSON.parse(raw);
const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext({ viewport: { width, height: 900 }, javaScriptEnabled: false });
  await context.route('**/*', route => route.abort());
  const page = await context.newPage();
  await page.setContent(html, { waitUntil: 'load', timeout: 10000 });
  const errors = await page.evaluate(({ selector, changes, style_rules }) => {
    const problems = [];
    const rules = style_rules.length ? style_rules : [{ selector, style_changes: changes }];
    const expectedByNode = new Map();
    for (const rule of rules) {
      const targets = [...document.querySelectorAll(rule.selector)];
      if (!targets.length) {
        problems.push(`找不到修改目标：${rule.selector}`);
        continue;
      }
      for (const [name, value] of Object.entries(rule.style_changes)) {
        if (!CSS.supports(name, value)) {
          problems.push(`${name} 的值无效`);
          continue;
        }
        for (const target of targets) {
          for (const node of [target, ...target.querySelectorAll('*')]) {
            // CSSOM expands shorthands such as `margin` into longhand names.
            // The program editor intentionally updates descendants only when
            // the exact property (or an applicable resetter shorthand) was
            // written inline, so inspect the original declaration names.
            const declaredNames = new Set((node.getAttribute('style') || '').split(';')
              .map(declaration => declaration.slice(0, declaration.indexOf(':')).trim().toLowerCase())
              .filter(Boolean));
            const resetters = new Set(['all']);
            if (['font-family', 'font-size', 'font-weight', 'line-height'].includes(name)) resetters.add('font');
            if (name === 'background-color') resetters.add('background');
            const updatedByProgram = declaredNames.has(name) || [...resetters].some(property => declaredNames.has(property)) ||
              (node.tagName === 'A' && name === 'color');
            if (node !== target && !updatedByProgram) continue;
            let expected = expectedByNode.get(node);
            if (!expected) {
              expected = [];
              expectedByNode.set(node, expected);
            }
            // Match the program editor's ordered cascade: a later, narrower
            // rule can intentionally override an earlier section-wide value.
            expected.push([name, value]);
          }
        }
      }
    }
    for (const [node, expectedDeclarations] of expectedByNode) {
      const expectedProperties = new Set(expectedDeclarations.map(([name]) => name));
      const probe = node.cloneNode(false);
      probe.removeAttribute('id');
      // Reapply the full ordered declaration sequence on one probe. Testing a
      // shorthand by itself ignores later longhand overrides and reports a
      // false failure (for example `border` followed by `border-color`).
      for (const [name, value] of expectedDeclarations) {
        probe.style.setProperty(name, value, 'important');
      }
      node.parentNode.insertBefore(probe, node.nextSibling);
      const expectedStyles = getComputedStyle(probe);
      for (const name of expectedProperties) {
        const affectsHorizontalMargin = expectedDeclarations.some(([property]) =>
          ['margin', 'margin-left', 'margin-right'].includes(property));
        const hasAutoMargin = affectsHorizontalMargin &&
          ['margin-left', 'margin-right'].some(property => probe.style.getPropertyValue(property).trim() === 'auto');
        if (hasAutoMargin) {
          // Computed auto margins are used values. A replaced element whose
          // image failed to load can fill its parent while its unloaded clone
          // has zero width, so comparing their resolved pixel margins rejects
          // a correctly applied centering rule. Compare the authored values,
          // then verify the resulting geometry when both horizontal margins
          // are auto.
          for (const property of ['margin-left', 'margin-right']) {
            if (node.style.getPropertyValue(property).trim() !== probe.style.getPropertyValue(property).trim()) {
              problems.push(`${property} 未按最终样式规则生效`);
            }
          }
          const centered = probe.style.getPropertyValue('margin-left').trim() === 'auto' &&
            probe.style.getPropertyValue('margin-right').trim() === 'auto';
          const parent = node.parentElement;
          if (centered && parent) {
            const rect = node.getBoundingClientRect();
            const parentRect = parent.getBoundingClientRect();
            const parentStyle = getComputedStyle(parent);
            const borderLeft = parseFloat(parentStyle.borderLeftWidth) || 0;
            const borderRight = parseFloat(parentStyle.borderRightWidth) || 0;
            const paddingLeft = parseFloat(parentStyle.paddingLeft) || 0;
            const paddingRight = parseFloat(parentStyle.paddingRight) || 0;
            const contentWidth = parent.clientWidth - paddingLeft - paddingRight;
            const contentCenter = parentRect.left + borderLeft + paddingLeft + contentWidth / 2;
            const elementCenter = (rect.left + rect.right) / 2;
            if (Math.abs(elementCenter - contentCenter) > 2) {
              problems.push('margin-left/right 未按最终样式规则生效');
            }
          }
          if (['margin', 'margin-left', 'margin-right'].includes(name)) continue;
        }
        const actual = getComputedStyle(node).getPropertyValue(name);
        const expected = expectedStyles.getPropertyValue(name);
        if (actual !== expected) problems.push(`${name} 未按最终样式规则生效`);
      }
      probe.remove();
    }
    return [...new Set(problems)];
  }, { selector, changes, style_rules });
  console.log(JSON.stringify({ valid: errors.length === 0, errors }));
} finally {
  await browser.close();
}
