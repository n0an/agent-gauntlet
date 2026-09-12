#!/usr/bin/env node
// Project-local StrykerJS adapter for mutation-evidence.py run-report.
// Install/pin @stryker-mutator/core and its test-runner plugin in the target project.
// The project's normal stryker.config.* supplies the test runner and build options.
// Stryker API verified at stryker-js@f2a49ff02437e3b7fe2682dba808ac93039895bf.
import { readFile } from 'node:fs/promises';
import { Stryker } from '@stryker-mutator/core';

const [report, scopeFile] = process.argv.slice(2);
if (!report || !scopeFile || process.argv.length !== 4) {
  throw new Error('usage: node stryker-runner.mjs <report.json> <scope.json>');
}
const scope = JSON.parse(await readFile(scopeFile, 'utf8'));
if (!Array.isArray(scope) || !scope.length || scope.some(path =>
  typeof path !== 'string' || !path || /[\\*?\[\]{}()!+@,\r\n]/.test(path) ||
  path.startsWith('/') || path.split('/').includes('..'))) {
  throw new Error('scope must contain literal repository-relative paths, not glob patterns');
}
await new Stryker({
  mutate: scope,
  reporters: ['json'],
  jsonReporter: { fileName: report },
  incremental: false,
  allowEmpty: false,
  thresholds: { high: 100, low: 100, break: 0 },
}).runMutationTest();
