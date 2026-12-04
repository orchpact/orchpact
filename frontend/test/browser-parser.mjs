// Point CANVAS_URL at a dedicated test service. This test explicitly publishes one author-approved revision.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });
const button = (name) => page.getByRole('button', { name, exact: true });
const label = (name) => page.getByLabel(name, { exact: true });
const posts = [];
const errors = [];
page.on('pageerror', e => errors.push(e.message));
page.on('request', r => {
  if (r.method() === 'POST') posts.push(new URL(r.url()).pathname);
});

async function exchange(name, path, method = 'POST') {
  const [r] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === method),
    button(name).click(),
  ]);
  const value = await r.json();
  assert.equal(r.status(), 200, JSON.stringify(value));
  return value;
}

async function generate(description) {
  await button('描述流程').click();
  await label('流程描述').fill(description);
  return exchange('生成草稿', '/api/parse');
}

const description = '生成文本或 Word 报告，Word 标题使用报告主题。';
const textOnly = '根据主题和材料写报告，只交付纯文本。用户预览后可以要求修改，确认后交付。';

try {
  await page.goto(process.env.CANVAS_URL || 'http://127.0.0.1:8765/');
  const first = await exchange('编译校验', '/api/compile');
  const text = await generate(textOnly);
  assert.ok(text.program_sha256 && !text.diagnostics.length);
  assert.equal(text.definition.workflows['report@3'].nodes.render, undefined);
  await button('保留当前草稿').click();
  assert.equal((await exchange('编译校验', '/api/compile')).program_sha256, first.program_sha256);

  const word = await generate(description);
  assert.equal(word.definition.workflows['report@3'].nodes.render.CALL.args.title, '$in.topic');
  assert.notEqual(word.program_sha256, first.program_sha256);
  await button('载入画布').click();
  await page.locator('[data-node-id="render"] .node-name').click();
  assert.equal(await label('调用参数 title').inputValue(), '$in.topic');
  await label('调用参数 body').selectOption('$in.material');
  await exchange('应用发布', '/api/releases', 'GET');
  assert.equal(await button('发布当前版本').isDisabled(), true);
  await button('关闭发布面板').click();
  const edited = await exchange('编译校验', '/api/compile');
  assert.notEqual(edited.program_sha256, word.program_sha256);
  assert.ok(!posts.includes('/api/releases') && !posts.includes('/api/runs'));
  const {releases} = await exchange('应用发布', '/api/releases', 'GET');
  const published = releases.find(r => r.program_sha256 === edited.program_sha256)
    || await exchange('发布当前版本', '/api/releases');
  assert.equal(published.program_sha256, edited.program_sha256);
  await button('关闭发布面板').click();
  console.log('PASS: offline text model generates distinct definitions; preserving the current draft, rewiring and explicit version publication.');

  // Simulate erroneous model outputs at the parser boundary. Their diagnostics come from the real
  // server compile endpoint; Python tests separately exercise parsing the same errors from injected models.
  for (const failure of ['interface', 'port', 'structure']) {
    const apiToken = await page.locator('meta[name="canvas-token"]').getAttribute('content');
    await page.route('**/api/parse', async route => {
      const candidate = route.request().postDataJSON().definition;
      if (failure === 'interface') candidate.resources.word.interface = 'document.invented.render@1';
      else if (failure === 'port') candidate.workflows['report@3'].nodes.render.next.args.file = '$draft.body';
      else delete candidate.workflows['report@3'].nodes.render.CALL;
      const response = await page.request.post(new URL('/api/compile', page.url()).href, {
        data: { definition: candidate }, headers: { 'X-Canvas-Token': apiToken },
      });
      const problem = await response.json();
      assert.equal(response.status(), 422, JSON.stringify(problem));
      await route.fulfill({ json: { definition: failure === 'structure' ? null : candidate,
        program_sha256: null, diagnostics: problem.diagnostics } });
    });
    const result = await generate(description);
    assert.ok(result.diagnostics.length);
    if (failure === 'structure') {
      assert.equal(await button('载入画布').count(), 0);
      await button('关闭流程解析').click();
      assert.equal((await exchange('编译校验', '/api/compile')).program_sha256, edited.program_sha256);
    } else {
      await button('载入画布').click();
      assert.equal(await button('运行工作流').isDisabled(), true);
      if (failure === 'interface') {
        assert.equal(result.diagnostics[0].source_path, 'resources.word.interface');
        await page.locator('[data-node-id="render"].invalid').waitFor();
        await button('恢复接口 document.word.render@1').click();
      } else {
        assert.equal(result.diagnostics[0].edge.port, 'file');
        await page.locator('[data-testid="edge-render-next"].invalid').waitFor({ state: 'attached' });
        await label('输入端口 file').selectOption('$out');
      }
      assert.equal((await exchange('编译校验', '/api/compile')).program_sha256, edited.program_sha256);
    }
    await page.unroute('**/api/parse');
  }
  // An author may generate a new entry revision. Its cached graph must survive a page reload.
  await page.route('**/api/parse', async route => {
    const next = route.request().postDataJSON().definition;
    const previous = next.application.entry;
    next.application.entry = 'report@4';
    next.workflows['report@4'] = next.workflows[previous];
    delete next.workflows[previous];
    const token = await page.locator('meta[name="canvas-token"]').getAttribute('content');
    const response = await page.request.post(new URL('/api/compile', page.url()).href, {
      data: { definition: next }, headers: { 'X-Canvas-Token': token },
    });
    const result = await response.json();
    assert.equal(response.status(), 200, JSON.stringify(result));
    await route.fulfill({ json: { ...result, definition: next, diagnostics: [] } });
  });
  const renamed = await generate(description);
  await button('载入画布').click();
  await page.reload();
  await button('打开工作流 report@4').waitFor();
  assert.equal((await exchange('编译校验', '/api/compile')).program_sha256, renamed.program_sha256);
  assert.deepEqual(errors, []);
  console.log('PASS: diagnostics locate the invented interface and incorrect file port; malformed output keeps the current graph.');
} finally {
  await browser.close();
}
