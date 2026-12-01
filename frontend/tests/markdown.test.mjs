import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

test('Markdown renders bold text and GFM tables as semantic HTML', () => {
  const markdown = '**Verified answer**\n\n| Department | HOD |\n| --- | --- |\n| Computer Engineering | Prof. A |';
  const html = renderToStaticMarkup(React.createElement(ReactMarkdown, { remarkPlugins: [remarkGfm] }, markdown));
  assert.match(html, /<strong>Verified answer<\/strong>/);
  assert.match(html, /<table>/);
  assert.match(html, /<th>Department<\/th>/);
});

test('Markdown renderer does not execute raw HTML from source text', () => {
  const html = renderToStaticMarkup(React.createElement(ReactMarkdown, null, '<img src=x onerror=alert(1)>'));
  assert.doesNotMatch(html, /<img\b/i);
});
