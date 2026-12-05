// Use tests/meeting_browser.py to provision a disposable real host, database, plugin and model.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { chromium } from 'playwright';

const canvas = new URL(process.env.CANVAS_URL);
const model = new URL(process.env.MODEL_FIXTURE_URL);
for (const url of [canvas, model]) assert.equal(url.origin, 'http://127.0.0.1:' + url.port);
const source = JSON.parse(await readFile(new URL('../../tests/fixtures/workflows/meeting-actions/workflow.json', import.meta.url)));
// The standalone package supplies the online model in this test workspace.
delete source.budget;
source.resources.writer = { kind: 'plugin', interface: 'model.text.generate@1', effects: ['plugin.model'], usage: 'request' };
source.workflows['main@1'].effects.allow = source.workflows['main@1'].effects.allow.map(e => e === 'model.writer' ? 'plugin.model' : e);
const app = source.application;
const base = '/api/applications/' + app.id;
const complete = '周禾整理回访记录，林青发送行动清单。';
const missing = '周禾整理回访记录，发送行动清单的负责人会上没定。';
const correct = '发送行动清单的负责人为林青。';
const expected = '整理回访记录｜负责人：周禾\n发送行动清单｜负责人：林青';
const browser = await chromium.launch();
try {
  const author = await browser.newPage({ viewport: { width: 1512, height: 980 } });
  author.setDefaultTimeout(8000);
  const errors = [];
  author.on('pageerror', err => errors.push(err.message));
  const button = (page, name) => page.getByRole('button', { name, exact: true });
  const label = (page, name) => page.getByLabel(name, { exact: true });
  async function get(path, page = author) {
    const r = await page.request.get(new URL(path, canvas).href);
    assert.ok(r.ok(), 'GET ' + path + ' ' + r.status());
    return r.json();
  }
  async function submit(page, name, path) {
    const [r] = await Promise.all([page.waitForResponse(res => res.request().method() === 'POST' &&
      new URL(res.url()).pathname === path, { timeout: 10000 }), button(page, name).click()]);
    const data = await r.json();
    assert.equal(r.status(), 200, path + ' ' + JSON.stringify(data));
    return data;
  }
  const count = async () => (await get(new URL('/test/call-count', model).href)).calls;
  async function startTrial(scope, material) {
    await button(author, '试运行').click();
    await label(author, '会议原文').fill(material);
    return submit(author, '开始运行', scope + '/runs');
  }
  const card = id => author.locator('[data-node-id="' + id + '"]');
  await author.goto(canvas.href);
  assert.equal((await get('/api/model')).configured, false);
  assert.deepEqual((await get('/api/releases')).releases, []);
  assert.equal((await get('/api/applications')).applications.filter(r => !r.builtin).length, 0);
  await button(author, '工作空间模型设置').click();
  await label(author, '模型服务地址').fill(model.href);
  await label(author, '模型名称').fill('loopback');
  await submit(author, '保存配置', '/api/model');
  await button(author, '关闭模型设置').click();

  await button(author, '工作空间应用').click();
  await label(author, '应用标识').fill(app.id);
  await label(author, '应用名称').fill(app.title);
  await label(author, '输入字段').fill('transcript');
  await label(author, '输入名称').fill(app.input_labels.transcript);
  await Promise.all([
    author.waitForURL(url => url.searchParams.get('app') === app.id),
    button(author, '创建空白应用').click(),
  ]);
  assert.deepEqual((await get(base + '/workflow')).definition.workflows['main@1'].nodes, {});

  await button(author, '工作空间插件').click();
  const alias = label(author, '检查行动项负责人 资源别名');
  const plugin = author.locator('section.installed-plugin').filter({ has: alias });
  await alias.fill('owners');
  await plugin.getByRole('button', { name: '绑定到工作空间' }).click();
  await author.getByText('已绑定 · owners', { exact: false }).waitFor();
  const textAlias = label(author, '文本模型 资源别名');
  const textPlugin = author.locator('section.installed-plugin').filter({ has: textAlias });
  await textAlias.fill('writer');
  await textPlugin.locator('select[name="config.connection"] option').nth(1).waitFor({ state: 'attached' });
  await textPlugin.getByRole('button', { name: '绑定到工作空间' }).click();
  await author.getByText('已绑定 · writer', { exact: false }).waitFor();
  await button(author, '关闭插件面板').click();
  async function node(tool, id, fields = {}) {
    await button(author, tool).click();
    await label(author, '节点标识').fill(id);
    for (const [key, value] of Object.entries(fields)) {
      if (key === '规则插件') await label(author, key).selectOption(value);
      else await author.getByRole('dialog', { name: tool }).getByRole('textbox', { name: key, exact: true }).fill(value);
    }
    await button(author, '添加节点').click();
  }
  await node('添加文本模型', 'extract', { '业务提示词': source.prompts.extract, '输出字段': 'items' });
  await node('添加规则分支', 'check', { '规则插件': 'owners' });
  await node('添加直接返回', 'result');
  await node('添加人工修订', 'revision', { '修订提示词': source.prompts.revision_edit });
  async function wire(from, out, to, input) {
    await label(author, '连线起点').selectOption(from);
    await label(author, '输出端口').selectOption(out);
    await label(author, '连线终点').selectOption(to);
    await label(author, '输入端口').selectOption(input);
    await button(author, '连接端口').click();
  }
  const sourcePort = label(author, '$input 输出 transcript');
  const modelInput = label(author, 'extract 输入 input');
  await sourcePort.dragTo(modelInput, { steps: 25 });
  await button(author, '移除连线 $input transcript extract').waitFor();
  await wire('extract', 'items', 'check', 'items');
  await wire('check', 'complete', 'result', 'value');
  await wire('check', 'missing', 'revision', 'source');
  await wire('revision', 'items', 'check', 'items');
  await button(author, '应用外观').click();
  const appearance = author.getByRole('dialog', { name: '应用外观' });
  await appearance.getByLabel('默认主题').selectOption('contrast');
  await appearance.getByLabel('输入表单布局').selectOption('columns');
  await appearance.getByLabel('会议原文').selectOption('line');
  await button(author, '应用到草稿').click();
  source.presentation = { version: 1, layout: 'columns', theme: 'contrast', fields: { transcript: 'line' } };
  const compiled = await submit(author, '编译校验', base + '/compile');
  assert.deepEqual((await get(base + '/workflow')).definition, source, 'Canvas wires reproduce the versioned example');
  await author.reload();
  await submit(author, '编译校验', base + '/compile');
  const trial = await startTrial(base, complete);
  assert.equal(trial.status, 'completed');
  assert.equal(trial.result, expected);
  await author.getByText(expected, { exact: true }).waitFor();
  await button(author, '关闭试运行').click();
  assert.deepEqual((await get(base + '/releases')).releases, []);
  assert.equal(await count(), 1);
  await button(author, '发布试运行快照').click();
  await author.getByText(trial.run_id, { exact: true }).waitFor();
  await author.getByText(compiled.program_sha256, { exact: true }).waitFor();
  const release = await submit(author, '确认发布此快照', base + '/trials/' + trial.run_id + '/publish');
  assert.equal(release.program_sha256, compiled.program_sha256);
  assert.equal(await count(), 1, 'Publish only the tried program, without a new model call');
  assert.deepEqual((await get('/api/releases')).releases, [], 'Report releases are independent');

  const reader = await browser.newPage();
  reader.setDefaultTimeout(8000);
  reader.on('pageerror', err => errors.push(err.message));
  const runPath = new URL('/api/apps/' + app.id + '/v/' + release.version + '/runs', release.url).pathname;
  await reader.goto(release.url);
  await reader.getByRole('heading', { name: app.title }).waitFor();
  assert.equal(await reader.locator('.runtime-shell').getAttribute('data-theme'), 'contrast');
  assert.equal(await reader.locator('.workflow-start-fields').getAttribute('data-layout'), 'columns');
  assert.equal(await label(reader, '会议原文').evaluate(el => el.tagName), 'INPUT');
  await label(reader, '会议原文').fill(complete);
  await label(reader, '主题').selectOption('default');
  assert.equal(await reader.locator('.runtime-shell').getAttribute('data-theme'), 'default');
  assert.equal(await label(reader, '会议原文').inputValue(), complete);
  assert.equal((await submit(reader, '开始运行', runPath)).result, expected);
  await reader.getByRole('link', { name: '开始新的运行' }).click();
  await label(reader, '会议原文').fill(missing);
  const wait = await submit(reader, '开始运行', runPath);
  assert.equal(wait.status, 'waiting');
  await reader.reload();
  await reader.getByText(/发送行动清单｜负责人：待定/).waitFor();
  const actionPath = runPath + '/' + wait.run_id + '/actions';
  const revise = reader.getByRole('textbox', { name: '提交修订', exact: true });
  await revise.fill('还没有确定。');
  const stillWaiting = await submit(reader, '提交修订', actionPath);
  assert.equal(stillWaiting.status, 'waiting');
  assert.notEqual(wait.binding.wait_id, stillWaiting.binding.wait_id);
  await revise.fill(correct);
  assert.equal((await submit(reader, '提交修订', actionPath)).result, expected);
  await reader.getByText(expected, { exact: true }).waitFor();
  assert.equal(await count(), 5);

  // Try two distinct prompts and then save a third, unfinished canvas revision.
  // Only the earlier selected trial should cross the document boundary.
  await button(author, '关闭发布面板').click();
  await card('extract').click();
  const keptPrompt = source.prompts.extract + '\n保留会议发言中明确指派的措辞。';
  const newerPrompt = source.prompts.extract + '\n按行动项优先级排序。';
  const afterPrompt = source.prompts.extract + '\n展示负责人部门。';
  const prompt = author.getByRole('textbox', { name: '业务提示词', exact: true });
  await prompt.fill(keptPrompt);
  const frozen = await submit(author, '编译校验', base + '/compile');
  const selected = await startTrial(base, complete);
  await button(author, '关闭试运行').click();
  await prompt.fill(newerPrompt);
  const newer = await submit(author, '编译校验', base + '/compile');
  const latest = await startTrial(base, complete);
  await button(author, '关闭试运行').click();
  assert.notEqual(selected.run_id, latest.run_id);
  assert.notEqual(frozen.program_sha256, newer.program_sha256);
  await prompt.fill(afterPrompt);
  await node('添加直接返回', 'after_trial');
  await submit(author, '保存草稿', base + '/draft');
  await author.reload();
  const liveDraft = (await get(base + '/workflow')).definition;
  assert.equal(liveDraft.prompts.extract, afterPrompt);
  assert.ok(liveDraft.workflows['main@1'].nodes.after_trial);
  await label(author, '选择试运行').selectOption(selected.run_id);
  const beforeTransfer = await count();
  const [download] = await Promise.all([
    author.waitForEvent('download'),
    button(author, '导出所选试运行').click(),
  ]);
  const filename = download.suggestedFilename();
  const file = await readFile(await download.path());
  assert.match(filename, /\.orchflow$/);
  const document = file.toString('utf8');
  assert.ok(document.startsWith('orchflow 1'));
  assert.ok(!document.includes(complete), 'The downloaded definition does not carry the trial transcript');
  assert.ok(!document.includes(model.href), 'The downloaded definition does not carry the workspace model endpoint');

  const copy = { id: 'meeting-portable', title: '行动项提取器 · 导入版' };
  const copyBase = '/api/applications/' + copy.id;
  await button(author, '工作空间应用').click();
  await button(author, '从文件导入').click();
  await label(author, '工作流文件').setInputFiles({ name: filename, mimeType: 'text/plain', buffer: file });
  await label(author, '新应用标识').fill(copy.id);
  await label(author, '新应用名称（可选）').fill(copy.title);
  await Promise.all([
    author.waitForURL(url => url.searchParams.get('app') === copy.id),
    button(author, '导入为新应用').click(),
  ]);
  await author.getByRole('heading', { name: copy.title, exact: true }).waitFor();
  assert.deepEqual((await get(copyBase + '/workflow')).definition, {
    ...source, application: { ...app, ...copy }, prompts: { ...source.prompts, extract: keptPrompt },
  });
  assert.deepEqual((await get(base + '/workflow')).definition, liveDraft);
  assert.deepEqual((await get(copyBase + '/trials')).runs, []);
  assert.deepEqual((await get(copyBase + '/releases')).releases, []);
  for (const name of ['$input transcript extract', 'extract items check', 'check complete result',
                      'check missing revision', 'revision items check']) {
    await button(author, '移除连线 ' + name).waitFor();
  }
  for (const name of ['$input', 'extract', 'check', 'result', 'revision']) await card(name).waitFor();
  await card('extract').click();
  assert.equal(await prompt.inputValue(), keptPrompt);
  assert.ok(await prompt.isEditable());
  await card('revision').click();
  assert.equal(await author.getByRole('textbox', { name: '修订提示词', exact: true }).inputValue(), source.prompts.revision_edit);
  const copyProgram = await submit(author, '编译校验', copyBase + '/compile');
  assert.equal(await count(), beforeTransfer, 'Reading a trial, importing and compiling never invoke the model');

  const copyWait = await startTrial(copyBase, missing);
  assert.equal(copyWait.status, 'waiting');
  const trace = await get(copyBase + '/runs/' + copyWait.run_id + '/trace/main%401/extract');
  assert.ok(trace.calls[0].prompt.includes(keptPrompt), 'The local model received the archived business prompt');
  await author.getByRole('textbox', { name: '提交修订', exact: true }).fill(correct);
  const copyDone = await submit(author, '提交修订', copyBase + '/runs/' + copyWait.run_id + '/actions');
  assert.equal(copyDone.result, expected);
  assert.equal(copyDone.status, 'completed');
  await button(author, '关闭试运行').click();
  await button(author, '发布试运行快照').click();
  await author.getByText(copyWait.run_id, { exact: true }).waitFor();
  assert.deepEqual((await get(copyBase + '/releases')).releases, [], 'Opening the confirmation does not publish');
  const copyRelease = await submit(author, '确认发布此快照', copyBase + '/trials/' + copyWait.run_id + '/publish');
  assert.equal(copyRelease.program_sha256, copyProgram.program_sha256);
  const publicCopy = author.getByRole('link', { name: '打开应用 v' + copyRelease.version });
  await publicCopy.waitFor();
  await reader.goto(await publicCopy.getAttribute('href'));
  await reader.getByRole('heading', { name: copy.title, exact: true }).waitFor();
  await label(reader, '会议原文').fill(complete);
  const copyRunPath = '/api/apps/' + copy.id + '/v/' + copyRelease.version + '/runs';
  assert.equal((await submit(reader, '开始运行', copyRunPath)).result, expected);
  assert.equal(await count(), beforeTransfer + 3);

  // A generic form must submit nominal types, including a record that contains a file.
  const fieldsFile = Buffer.from(`orchflow 1
app typed-intake {
  title = "资料登记"
  entry = main@1
  input_labels = { intake = "资料" mode = "处理方式" }
}
budget { payer = instance.original_payer scope = instance_and_descendants max_credits = 1 }
type State { enum = [draft, ready] }
type Attachment { file_media = "application/octet-stream" }
type Pages { files_media = ["image/png", "application/pdf"] }
type Details { record = { name = NonemptyText note = Text state = State } }
type Intake { record = { details = Details attachment = Attachment pages = Pages } }
flow main@1 {
  inputs = { intake = Intake mode = { enum = [check, deliver] default = deliver } }
  output = Intake
  effects = { allow = [read.args] }
  entry = finish
  node finish { RETURN $in.intake }
}
`);
  const fieldsBase = '/api/applications/typed-intake';
  await button(author, '关闭发布面板').click();
  await button(author, '工作空间应用').click();
  await button(author, '从文件导入').click();
  await label(author, '工作流文件').setInputFiles({ name: 'intake.orchflow', mimeType: 'text/plain', buffer: fieldsFile });
  await label(author, '新应用标识').fill('typed-intake');
  await Promise.all([
    author.waitForURL(url => url.searchParams.get('app') === 'typed-intake'),
    button(author, '导入为新应用').click(),
  ]);
  const fieldsProgram = await submit(author, '编译校验', fieldsBase + '/compile');
  const attachment = Buffer.alloc(2 * 1024 * 1024 + 1, 0x6f);
  async function fillTypedForm(page) {
    await page.getByRole('group', { name: '资料', exact: true }).waitFor();
    await label(page, 'name').fill('回执内容');
    await label(page, 'state').selectOption('ready');
    assert.equal(await label(page, '处理方式').inputValue(), 'deliver');
    await label(page, 'attachment').setInputFiles({ name: 'receipt.bin', mimeType: 'application/octet-stream', buffer: attachment });
    await label(page, 'pages').setInputFiles(['10', '2'].map(n =>
      ({ name: 'page' + n + '.png', mimeType: 'image/png', buffer: Buffer.from(n) })));
    const order = page.getByRole('list', { name: '文件处理顺序' });
    assert.match(await order.getByRole('listitem').first().innerText(), /page2\.png/);
    await button(page, '上移 page10.png').click();
    assert.match(await order.getByRole('listitem').first().innerText(), /page10\.png/);
  }
  await button(author, '试运行').click();
  await fillTypedForm(author);
  const fieldsTrial = await submit(author, '开始运行', fieldsBase + '/runs');
  assert.deepEqual(fieldsTrial.result, {
    details: { name: '回执内容', note: '', state: 'ready' },
    attachment: { media_type: 'application/octet-stream', data: attachment.toString('base64') },
    pages: ['10', '2'].map(n => ({ media_type: 'image/png', data: Buffer.from(n).toString('base64') })),
  });
  const savedInputs = await get(fieldsBase + '/trials/' + fieldsTrial.run_id + '/inputs');
  assert.deepEqual(savedInputs.inputs, {
    intake: fieldsTrial.result,
    mode: 'deliver',
  });
  await button(author, '关闭试运行').click();
  await button(author, '发布试运行快照').click();
  const fieldsRelease = await submit(author, '确认发布此快照', fieldsBase + '/trials/' + fieldsTrial.run_id + '/publish');
  assert.equal(fieldsRelease.program_sha256, fieldsProgram.program_sha256);
  await reader.goto(fieldsRelease.url);
  await fillTypedForm(reader);
  const fieldsRun = await submit(reader, '开始运行', '/api/apps/typed-intake/v/' + fieldsRelease.version + '/runs');
  assert.deepEqual(fieldsRun.result, fieldsTrial.result);
  const [fileDelivery] = await Promise.all([reader.waitForEvent('download'), button(reader, '下载文件').click()]);
  assert.deepEqual(await readFile(await fileDelivery.path()), attachment);

  await author.goto(canvas.href);
  await submit(author, '编译校验', '/api/compile');
  await button(author, '运行工作流').click();
  await label(author, 'topic').fill('交付回顾');
  await author.getByRole('textbox', { name: 'material', exact: true }).fill('里程碑已完成。');
  await label(author, 'format').selectOption('text');
  const report = await submit(author, '开始运行', '/api/runs');
  assert.equal(report.status, 'waiting');
  const delivery = await submit(author, '确认定稿', '/api/runs/' + report.run_id + '/confirm');
  assert.deepEqual(delivery.candidate, report.candidate);
  assert.deepEqual(errors, []);
  console.log('PASS: blank canvas, .orchflow export and import, typed fields and file delivery, publication, and report regression.');
} finally {
  await browser.close();
}
