// Run against a fresh disposable canvas and the loopback fixture in tests/workspace_model_fixture.py.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const canvas = new URL(process.env.CANVAS_URL);
const model = new URL(process.env.MODEL_FIXTURE_URL);
for (const url of [canvas, model]) {
  assert.equal(url.protocol, 'http:');
  assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname), 'Use isolated loopback services.');
}
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1500, height: 960 } });
  const errors = [];
  const writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.method() === 'POST') writes.push(new URL(request.url()).pathname);
  });
  const button = name => page.getByRole('button', { name, exact: true });
  const label = name => page.getByLabel(name, { exact: true });
  const testId = id => page.getByTestId(id);
  async function get(path, origin = canvas) {
    const response = await page.request.get(new URL(path, origin).href);
    assert.equal(response.status(), 200, path);
    return response.json();
  }
  const count = async () => (await get('/test/call-count', model)).calls;
  async function submit(name, path) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === path),
      button(name).click(),
    ]);
    const body = await response.json();
    assert.equal(response.status(), 200, body.code || body.error);
    return { body, sent: response.request().postDataJSON() };
  }
  async function trace(id, node) {
    const { calls } = await get('/api/runs/' + id + '/trace/write%402/' + node);
    assert.equal(calls.length, 1);
    return calls[0];
  }
  async function showHistory() {
    await button('试运行历史').click();
    await page.getByRole('dialog', { name: '试运行历史', exact: true }).waitFor();
  }
  const fields = ['prompt', 'messages', 'inputs', 'output', 'raw_response'];
  async function checkPair(firstId, secondId, node, left, right) {
    await label('前一次试运行').selectOption(firstId);
    await label('后一次试运行').selectOption(secondId);
    await label('对比节点').selectOption(JSON.stringify(['write@2', node]));
    for (const [side, call] of [['before', left], ['after', right]]) {
      for (const field of fields) {
        const cell = testId(side + '-' + field);
        const expected = call[field];
        if (typeof expected === 'string') {
          // A stale response for a previous selection must never appear as the selected execution.
          await cell.filter({ hasText: expected }).waitFor();
          assert.equal(await cell.textContent(), expected);
        } else {
          await cell.waitFor();
          assert.deepEqual(JSON.parse(await cell.textContent()), expected);
        }
      }
    }
  }

  await page.goto(canvas.href);
  assert.deepEqual((await get('/api/trials')).runs, [], 'Use an empty disposable canvas.');
  assert.deepEqual((await get('/api/releases')).releases, []);
  assert.equal((await get('/api/model')).configured, false);
  assert.equal(await count(), 0);
  await button('工作空间模型设置').click();
  await label('模型服务地址').fill(model.href);
  await label('模型名称').fill('fixture-report');
  await submit('保存配置', '/api/model');
  await button('关闭模型设置').click();
  await button('描述流程').click();
  await label('流程描述').fill('先列提纲，再按提纲写报告');
  await submit('生成草稿', '/api/parse');
  await button('载入画布').click();
  const firstCompile = await submit('编译校验', '/api/compile');
  await button('运行工作流').click();
  const inputs = { topic: '回访问卷', material: '收到 17 份问卷。\n其中 5 份提到检索速度。', format: 'text' };
  await label('topic').fill(inputs.topic);
  await label('material').fill(inputs.material);
  await label('format').selectOption(inputs.format);
  const first = await submit('开始运行', '/api/runs');
  const a = first.body.run_id;
  assert.deepEqual(first.sent.inputs, inputs);
  assert.equal(first.body.status, 'waiting');
  await button('关闭试运行').click();
  const oldDraft = await trace(a, 'compose');
  assert.equal(await count(), 3); // One parse, one outline and one draft.

  await button('打开工作流 write@2').click();
  await page.locator('[data-node-id="compose"] .node-name').click();
  const prompt = label('业务提示词');
  const amended = await prompt.inputValue() + '\n将正文首行写成「证据摘要」。';
  await prompt.fill(amended);
  const secondCompile = await submit('编译校验', '/api/compile');
  const expectedDefinition = structuredClone(firstCompile.sent.definition);
  const promptRef = expectedDefinition.workflows['write@2'].nodes.compose.CALL.prompt;
  expectedDefinition.prompts[promptRef] = amended;
  assert.deepEqual(secondCompile.sent.definition, expectedDefinition);
  assert.notEqual(secondCompile.body.program_sha256, firstCompile.body.program_sha256);

  await showHistory();
  await label('前一次试运行').selectOption(a);
  await testId('compare-before').getByRole('button', { name: '复用这次输入' }).click();
  assert.equal(await label('topic').inputValue(), inputs.topic);
  assert.equal(await page.getByRole('textbox', { name: 'material', exact: true }).inputValue(), inputs.material);
  assert.equal(await label('format').inputValue(), inputs.format);
  assert.equal(await count(), 3, 'Opening a prefilled form must be read-only.');
  const second = await submit('开始运行', '/api/runs');
  const b = second.body.run_id;
  assert.notEqual(a, b);
  assert.notEqual(first.sent.request_key, second.sent.request_key);
  assert.deepEqual(first.sent.inputs, second.sent.inputs);
  assert.equal(second.sent.program_sha256, secondCompile.body.program_sha256);
  assert.equal(second.body.status, 'waiting');
  await button('关闭试运行').click();
  const newDraft = await trace(b, 'compose');
  assert.deepEqual(oldDraft.inputs, newDraft.inputs);
  assert.notEqual(oldDraft.prompt, newDraft.prompt);
  assert.equal(newDraft.output.body, '证据摘要\n' + oldDraft.output.body);
  const originalOutline = await trace(a, 'outline');
  const nextOutline = await trace(b, 'outline');
  assert.equal(originalOutline.output.points, oldDraft.inputs.outline);
  assert.equal(nextOutline.output.points, newDraft.inputs.outline);
  assert.equal(await count(), 5);

  const writesBeforeView = [...writes];
  await showHistory();
  await checkPair(a, b, 'compose', oldDraft, newDraft);
  await checkPair(b, a, 'compose', newDraft, oldDraft);
  await checkPair(a, b, 'outline', originalOutline, nextOutline);
  const dialog = page.getByRole('dialog', { name: '试运行历史', exact: true });
  const desktopWidth = (await dialog.boundingBox()).width;
  assert.ok(desktopWidth > 850, 'Desktop comparison width: ' + desktopWidth);
  await page.setViewportSize({ width: 390, height: 844 });
  const mobile = await dialog.evaluate(el => {
    const content = el.querySelector('.dialog-content');
    const { left, right } = el.getBoundingClientRect();
    return { left, right, viewport: window.innerWidth, content: content.clientWidth, scroll: content.scrollWidth };
  });
  assert.ok(mobile.left >= 0 && mobile.right <= mobile.viewport && mobile.scroll <= mobile.content + 1, JSON.stringify(mobile));
  await page.setViewportSize({ width: 1500, height: 960 });
  await page.reload();
  await showHistory();
  await checkPair(a, b, 'compose', oldDraft, newDraft);
  assert.deepEqual(await trace(a, 'compose'), oldDraft);
  const { runs } = await get('/api/trials');
  assert.deepEqual(runs.map(r => [r.run_id, r.program_sha256]),
    [[b, secondCompile.body.program_sha256], [a, firstCompile.body.program_sha256]]);
  assert.deepEqual(writes, writesBeforeView);
  assert.equal(await count(), 5);
  assert.deepEqual((await get('/api/releases')).releases, []);
  assert.deepEqual(errors, []);
  console.log('Layout: desktop dialog width ' + desktopWidth + 'px, mobile content width ' + mobile.content +
    'px, scroll width ' + mobile.scroll + 'px.');
  console.log('PASS: two separately compiled drafts reused the same input; both actual requests and replies survived node switching and reload, with five model calls and zero releases.');

  if (process.argv.includes('--publish')) {
    await button('关闭试运行历史').click();
    await button('打开工作流 write@2').click();
    await page.locator('[data-node-id="compose"] .node-name').click();
    const thirdPrompt = amended + '\n最后一行说明仍待核实的资料。';
    await prompt.fill(thirdPrompt);
    assert.ok(await button('运行工作流').isDisabled(), 'The latest draft has not been compiled.');
    await showHistory();
    await checkPair(a, b, 'compose', oldDraft, newDraft);

    const confirmation = page.getByRole('dialog', { name: '发布试运行快照', exact: true });
    async function choose(side, runId, digest) {
      await testId('compare-' + side).getByRole('button', { name: '选择这次发布', exact: true }).click();
      await confirmation.waitFor();
      await confirmation.getByText(runId, { exact: true }).waitFor();
      await confirmation.getByText(digest, { exact: true }).waitFor();
    }
    // Cancel B first. Publishing A must use neither the cancelled run nor the uncompiled third draft.
    await choose('after', b, secondCompile.body.program_sha256);
    await button('返回对比').click();
    assert.deepEqual((await get('/api/releases')).releases, []);
    const digestA = firstCompile.body.program_sha256;
    await choose('before', a, digestA);
    assert.deepEqual(writes, writesBeforeView, 'Choosing and cancelling a trial must be read-only.');
    assert.equal(await count(), 5);

    const publishPath = '/api/trials/' + a + '/publish';
    // Simulate a repeated HTTP delivery of the exact confirmation.
    let replay;
    await page.route('**' + publishPath, async route => {
      const firstReply = await route.fetch();
      const retry = await route.fetch();
      replay = { status: retry.status(), body: await retry.json() };
      await route.fulfill({ response: firstReply });
    });
    const { body: release, sent } = await submit('确认发布此快照', publishPath);
    assert.deepEqual(sent, { program_sha256: digestA, confirmed: true });
    assert.deepEqual(replay, { status: 200, body: release });
    assert.equal(release.version, 1);
    assert.equal(release.program_sha256, digestA);
    assert.deepEqual((await get('/api/releases')).releases, [release]);
    const link = confirmation.getByRole('link', { name: '打开应用 v1', exact: true });
    await link.waitFor();
    assert.equal(await link.getAttribute('href'), release.url);
    assert.deepEqual(writes, [...writesBeforeView, publishPath]);
    assert.equal(await count(), 5, 'Publishing and replaying confirmation must not contact the model.');
    await button('返回对比').click();
    await button('关闭试运行历史').click();
    assert.equal(await prompt.inputValue(), thirdPrompt);
    assert.deepEqual((await get('/api/runs/' + b)).binding, second.body.binding);

    // Exercise the released application in a new reader session, after measuring publication.
    const reader = await browser.newPage();
    reader.on('pageerror', error => errors.push(error.message));
    const appPath = '/api/apps/report-assistant/v/1';
    const [contract] = await Promise.all([
      reader.waitForResponse(r => r.request().method() === 'GET' && new URL(r.url()).pathname === appPath),
      reader.goto(release.url),
    ]);
    assert.equal((await contract.json()).program_sha256, digestA);
    assert.equal(await count(), 5);
    await reader.getByLabel('topic', { exact: true }).fill(inputs.topic);
    await reader.getByLabel('material', { exact: true }).fill(inputs.material);
    await reader.getByLabel('format', { exact: true }).selectOption('text');
    const [preview] = await Promise.all([
      reader.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === appPath + '/runs'),
      reader.getByRole('button', { name: '开始运行', exact: true }).click(),
    ]);
    assert.equal(preview.status(), 200);
    assert.deepEqual((await preview.json()).candidate.source.value, oldDraft.output);
    assert.equal(await count(), 7, 'Only the reader starting a new report triggers outline and writing calls.');
    assert.deepEqual(errors, []);
    console.log('PASS: with draft C open, cancelling B then publishing A created one release of A; confirmation and replay made zero model calls. A fresh reader reproduced A.');
  }
} finally {
  await browser.close();
}
