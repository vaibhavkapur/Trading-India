// Offline UI logic, accessibility (WCAG/ARIA), and static security checks.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const rootDir = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..', '..');
const terminalHelpers = require(path.join(rootDir, 'web', 'static', 'terminal.js'));

// 1. Fixed-point INR formatting & unknown preservation.
assert.equal(terminalHelpers.formatINRPaise(12550), '₹125.50');
assert.equal(terminalHelpers.formatINRPaise(25000000), '₹2,50,000.00');
assert.equal(terminalHelpers.formatINRPaise(-1050), '-₹10.50');
assert.equal(terminalHelpers.formatINRPaise(null), 'Unknown');
assert.equal(terminalHelpers.formatINRPaise(undefined), 'Unknown');

// 2. Stale/unknown quote disables price-dependent paper actions in UI logic.
const freshRes = terminalHelpers.evaluateQuoteActionability({
  freshness: 'FRESH',
  price_dependent_actions_enabled: true,
});
assert.equal(freshRes.enabled, true);

const staleRes = terminalHelpers.evaluateQuoteActionability({
  freshness: 'STALE',
  price_dependent_actions_enabled: false,
  stale_reason: 'quote stale (170000ms > 30000ms threshold)',
});
assert.equal(staleRes.enabled, false);
assert.match(staleRes.reason, /stale/i);

const unknownRes = terminalHelpers.evaluateQuoteActionability({
  freshness: 'UNKNOWN',
  price_dependent_actions_enabled: false,
});
assert.equal(unknownRes.enabled, false);

// 3. Account switching reset clears all prior account state so positions never leak.
const reset = terminalHelpers.buildAccountSwitchResetState('acc-upstox-01');
assert.equal(reset.accountId, 'acc-upstox-01');
assert.equal(reset.portfolio, null);
assert.deepEqual(reset.quotes, []);
assert.deepEqual(reset.blotter, []);
assert.equal(reset.preview, null);
assert.equal(reset.receipt, null);

// 4. Accessibility & offline-asset checks on index.html, terminal.js, and styles.css.
const html = fs.readFileSync(path.join(rootDir, 'web', 'static', 'index.html'), 'utf8');
const js = fs.readFileSync(path.join(rootDir, 'web', 'static', 'terminal.js'), 'utf8');
const css = fs.readFileSync(path.join(rootDir, 'web', 'static', 'styles.css'), 'utf8');

assert.match(html, /<html lang="en">/, 'HTML must declare lang attribute');
assert.match(html, /class="skip-link"/, 'HTML must provide a keyboard skip link');
assert.doesNotMatch(html, /https?:\/\//, 'HTML must not depend on external CDNs');
assert.match(css, /:focus-visible/, 'CSS must provide visible keyboard focus indicators');

for (const a11yPattern of [
  /role:\s*'alert'/,
  /'aria-live':\s*'polite'/,
  /'aria-label':\s*'Select linked broker account'/,
  /scope:\s*'col'/,
  /'aria-pressed'/,
  /h\('header'/,
  /h\('main'/,
  /h\('nav'/,
  /h\('aside'/,
]) {
  assert.match(js, a11yPattern, `terminal.js missing accessibility pattern: ${a11yPattern}`);
}

console.log('UI and accessibility tests passed (all assertions verified offline).');
