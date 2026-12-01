import assert from 'node:assert/strict';
import test from 'node:test';

// Mirror of linkCitations in src/components/Chat.tsx (kept dependency-free so it runs under plain node).
function linkCitations(text, citations) {
  return text.replace(/\[(\d+)\](?!\()/g, (_m, n) => {
    const c = citations.find((x) => x.ref === Number(n));
    return c ? `[${n}](${c.url} "cite")` : '';
  });
}

test('known citation markers become links, unknown ones are dropped', () => {
  const out = linkCitations('Fee is Rs. 1,00,000 [1]. Unverified [7].', [{ ref: 1, url: 'https://www.pccoepune.com/fee.pdf#page=2' }]);
  assert.equal(out, 'Fee is Rs. 1,00,000 [1](https://www.pccoepune.com/fee.pdf#page=2 "cite"). Unverified .');
});

test('existing markdown links are not rewritten', () => {
  assert.equal(linkCitations('[1](https://x)', [{ ref: 1, url: 'https://y' }]), '[1](https://x)');
});
