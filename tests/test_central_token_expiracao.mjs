// Mitigação do token da Central (auditoria 15/12/2026): token guardado
// expira — sessão 12h, "manter conectado" 30 dias — e token salvo sem
// carimbo de expiração (versões anteriores) é apagado na abertura.
// Rode com `node --test tests/test_central_token_expiracao.mjs`.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const js = fs.readFileSync(path.join(ROOT, 'admin', 'assets', 'app.js'), 'utf8');

test('prazos de expiração definidos: sessão 12h, lembrado 30 dias', () => {
  assert.ok(js.includes('SESSAO_MS=12*60*60*1000'));
  assert.ok(js.includes('LEMBRADO_MS=30*24*60*60*1000'));
});

test('token vencido ou sem carimbo é apagado ao abrir', () => {
  assert.ok(js.includes("function tokenValido(storage)"));
  assert.ok(js.includes("expira>Date.now()"));
  assert.ok(js.includes('const savedToken=tokenValido(localStorage)'));
  assert.ok(js.includes('token:tokenValido(sessionStorage)||savedToken'));
});

test('salvar conexão carimba a expiração nos dois storages', () => {
  assert.ok(js.includes("sessionStorage.setItem('roboTokenExpiraEm',String(Date.now()+SESSAO_MS))"));
  assert.ok(js.includes("localStorage.setItem('roboTokenExpiraEm',String(Date.now()+LEMBRADO_MS))"));
});

test('limpar conexão apaga também o carimbo', () => {
  assert.ok(js.includes("sessionStorage.removeItem('roboTokenExpiraEm')"));
  assert.ok(js.includes("localStorage.removeItem('roboTokenExpiraEm')"));
});
