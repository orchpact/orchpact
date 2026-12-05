// Use a clean workspace on a local test server backed by isolated PostgreSQL.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const mode = process.env.CANVAS_PLUGIN_MODE || 'unbound';
assert.ok(['unbound', 'bind', 'install-live'].includes(mode), 'unknown CANVAS_PLUGIN_MODE');
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
page.setDefaultTimeout(10000);
const errors = [];
const starts = [];
page.on('pageerror', (error) => errors.push(error.message));
page.on('request', (request) => {
  if (new URL(request.url()).pathname === '/api/runs' && request.method() === 'POST')
    starts.push(request.postDataJSON());
});
const button = (name) => page.getByRole('button', { name, exact: true });
const label = (name) => page.getByLabel(name, { exact: true });

async function exchange(name, path, method = 'POST') {
  const [response] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).pathname === path && r.request().method() === method),
    button(name).click(),
  ]);
  const body = await response.json();
  assert.equal(response.status(), 200, JSON.stringify(body));
  return body;
}

async function fillRun() {
  await exchange('运行工作流', '/api/plugins', 'GET');
  await label('topic').fill('插件绑定验收');
  await label('material').fill('画布需按工作空间发现导出插件。');
}

async function verifyPalette(available) {
  await button('连线').click();
  await button('编辑连线 choose.docx → render').click();
  assert.equal(await label('调用资源').locator('option[value="word"]').count(), available ? 1 : 0);
}

async function confirm(view) {
  const result = await exchange('确认定稿', '/api/runs/' + view.run_id + '/confirm');
  assert.equal(result.status, 'completed');
  assert.deepEqual(result.binding, view.binding);
  await button('关闭试运行').click();
}

try {
  const workflowResponse = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/workflow');
  await page.goto(process.env.CANVAS_URL ?? 'http://127.0.0.1:8765/');
  const { catalog, definition } = await (await workflowResponse).json();
  const wordInterface = definition.resources.word.interface;
  const isWord = (plugin) => plugin.interface === wordInterface;
  assert.equal(
    catalog.plugins.some(isWord),
    mode === 'bind',
    'test server has the wrong initial plugin installation',
  );
  assert.equal(catalog.resources.word.status, 'unbound', 'requires a workspace with no Word binding');
  await verifyPalette(false);
  await exchange('编译校验', '/api/compile');
  await fillRun();
  await label('format').selectOption('docx');
  const warning = page.getByRole('status').filter({ hasText: '当前选项缺少资源绑定' });
  await warning.waitFor();
  assert.match(await warning.innerText(), /word/);
  assert.equal(await button('开始运行').isDisabled(), true);
  assert.equal(starts.length, 0);
  await label('format').selectOption('text');
  const text = await exchange('开始运行', '/api/runs');
  assert.equal(text.candidate.tag, 'text');
  await confirm(text);
  console.log('PASS: missing workspace binding blocks Word before start; text still delivers.');

  if (mode !== 'unbound') {
    let listing = await exchange('工作空间插件', '/api/plugins', 'GET');
    if (mode === 'install-live') {
      console.log('READY_FOR_INSTALL');
      const deadline = Date.now() + 120000;
      while (!listing.plugins.some(isWord) && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        listing = await exchange('刷新插件', '/api/plugins', 'GET');
      }
    }
    const word = listing.plugins.find(isWord);
    assert.ok(word, 'expected the installed Word plugin to be discoverable after refresh');
    assert.equal(listing.resources.word.status, 'unbound');
    assert.deepEqual(word.bindings, []);
    assert.equal(await label(word.name + ' 资源别名').inputValue(), 'word');
    const section = page.locator('section.installed-plugin').filter({ has: label(word.name + ' 资源别名') });
    const [response] = await Promise.all([
      page.waitForResponse((r) => new URL(r.url()).pathname === '/api/plugins/bind'),
      section.getByRole('button', { name: '绑定到工作空间', exact: true }).click(),
    ]);
    const bound = await response.json();
    assert.equal(response.status(), 200, JSON.stringify(bound));
    assert.equal(bound.workspace_id, catalog.workspace_id);
    assert.equal(bound.resources.word.status, 'bound');
    assert.ok(bound.plugins.find(isWord).bindings.includes('word'));
    await button('关闭插件面板').click();
    await verifyPalette(true);
    await fillRun();
    await label('format').selectOption('docx');
    const docx = await exchange('开始运行', '/api/runs');
    assert.equal(docx.candidate.tag, 'docx');
    assert.equal(Buffer.from(docx.candidate.payload.data, 'base64').toString('ascii', 0, 2), 'PK');
    await confirm(docx);
    console.log('PASS: live discovery, workspace binding, insert palette, Word preview and delivery.');
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
