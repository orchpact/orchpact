// Supply a disposable canvas and a local Chat Completions test double. This test saves a model and publishes one version.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const canvas = process.env.CANVAS_URL;
const endpoint = process.env.MODEL_FIXTURE_URL;
assert.ok(canvas && endpoint, 'Set CANVAS_URL and MODEL_FIXTURE_URL to the isolated test services.');
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(new URL(endpoint).hostname));
const browser = await chromium.launch();
const author = await browser.newPage({ viewport: { width: 1520, height: 940 } });
const errors = [];
author.on('pageerror', e => errors.push(e.message));
const button = (page, name) => page.getByRole('button', { name, exact: true });
const label = (page, name) => page.getByLabel(name, { exact: true });
const secret = 'offline-test-key';
const faultTopic = '测试首次提纲格式错误/' + Date.now();
const canvasTopic = faultTopic + '/画布';
const userTopic = faultTopic + '/用户';
async function exchange(page, name, path, method = 'POST') {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === method && new URL(r.url()).pathname === path),
    button(page, name).click(),
  ]);
  const body = await response.json();
  assert.equal(response.status(), 200, body.code || body.error);
  return { data: body, sent: method === 'POST' ? response.request().postDataJSON() : null };
}
async function inspectSettings() {
  return (await exchange(author, '工作空间模型设置', '/api/model', 'GET')).data;
}
const storeLeaksKey = page => page.evaluate(key => [localStorage, sessionStorage].some(
  storage => Object.entries(storage).some(([name, value]) => (name + value).includes(key))), secret);
async function invalidStart(page, name, path) {
  const [failed] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === path),
    button(page, name).click(),
  ]);
  assert.equal((await failed.json()).code, 'model_response_invalid');
  await button(page, '重新生成').waitFor();
  return failed.request().postDataJSON();
}

async function recoverStart(app, base) {
  const route = '**' + base + '/runs';
  const rejected = await invalidStart(app, '开始运行', base + '/runs');
  const keys = [];
  await app.route(route, async intercepted => {
    keys.push(intercepted.request().postDataJSON().request_key);
    if (keys.length === 1) {
      const committed = await intercepted.fetch();
      assert.equal(committed.status(), 200);
      await intercepted.abort('failed');
    } else await intercepted.continue();
  });
  await button(app, '重新生成').click();
  await app.getByRole('alert').waitFor();
  assert.equal(await button(app, '重新生成').count(), 0);
  const result = await exchange(app, '开始运行', base + '/runs');
  await app.unroute(route);
  assert.equal(keys.length, 2);
  assert.match(keys[0], /^[0-9a-f-]{36}$/i);
  assert.notEqual(keys[0], rejected.request_key);
  assert.equal(keys[0], keys[1]);
  return result.data;
}

async function inspectTrialTrace(runId, select) {
  const panel = author.getByRole('region', { name: '试运行记录', exact: true });
  const commands = [];
  const observe = request => {
    if (request.method() === 'POST') commands.push(new URL(request.url()).pathname);
  };
  author.on('request', observe);
  async function detail(name) {
    const summary = panel.locator('summary').filter({ hasText: new RegExp('^' + name + '$') });
    const block = summary.locator('..');
    if (await block.getAttribute('open') === null) await summary.click();
    return block;
  }
  function port(block, name) {
    return block.locator('dt').filter({ hasText: new RegExp('^' + name + '$') }).locator('+ dd pre');
  }
  async function nodeRecord(flow, node) {
    await select(flow, node);
    const path = '/api/runs/' + runId + '/trace/' + encodeURIComponent(flow) + '/' + encodeURIComponent(node);
    const response = await author.request.get(new URL(path, canvas).href);
    assert.equal(response.status(), 200);
    return (await response.json()).calls;
  }
  try {
    const [outline] = await nodeRecord('write@2', 'outline');
    assert.equal(await (await detail('完整提示词')).locator('pre').textContent(), outline.prompt);
    assert.equal(await (await detail('模型原文')).locator('pre').textContent(), outline.raw_response);
    const result = await port(await detail('节点输出'), 'points').textContent();
    assert.equal(result, outline.output.points);
    const [draft] = await nodeRecord('write@2', 'compose');
    const received = await port(await detail('输入'), 'outline').textContent();
    assert.equal(received, result);
    assert.equal(received, draft.inputs.outline);
    assert.equal(await (await detail('完整提示词')).locator('pre').textContent(), draft.prompt);

    const [first, second] = await nodeRecord('revise@2', 'edit');
    const chooser = label(author, '选择节点调用');
    await chooser.waitFor();
    assert.equal(await chooser.inputValue(), String(second.sequence));
    assert.equal(await port(await detail('输入'), 'note').textContent(), '注明样本范围');
    await chooser.selectOption(String(first.sequence));
    assert.equal(await port(await detail('输入'), 'note').textContent(), '增加记录日期');
    assert.equal(await (await detail('模型原文')).locator('pre').textContent(), first.raw_response);

    // The active editor can continue changing its draft while the trace shows the old, sent message.
    await author.getByRole('textbox', { name: '业务提示词', exact: true }).fill('查看记录后才修改的指令。');
    assert.equal(await (await detail('完整提示词')).locator('pre').textContent(), first.prompt);
    await author.reload();
    await nodeRecord('write@2', 'outline');
    assert.equal(await port(await detail('节点输出'), 'points').textContent(), result);
    assert.deepEqual(commands, []);
  } finally {
    author.off('request', observe);
  }
  console.log('PASS: read-only node records preserve the model request and raw reply, outline wiring, and both revisions.');
}

async function editPromptsAndRun(proposal, release) {
  await button(author, '关闭发布面板').click();
  const field = author.getByRole('textbox', { name: '业务提示词', exact: true });
  const select = async (flow, node) => {
    await button(author, '打开工作流 ' + flow).click();
    await author.locator('[data-node-id="' + node + '"] .node-name').click();
  };
  await select(proposal.application.entry, 'render');
  assert.equal(await field.count(), 0, 'A Word plugin call has no model prompt.');
  const edits = [
    ['write@2', 'outline', '按时间顺序列出三条要点。\n保留涉及的日期。'],
    ['write@2', 'compose', '根据收到的提纲撰写报告，逐一列出证据。'],
    ['revise@2', 'edit', '按审阅意见修订原稿，检查证据与日期。'],
  ];
  for (const [flow, node, text] of edits) {
    await select(flow, node);
    const name = proposal.workflows[flow].nodes[node].CALL.prompt;
    assert.equal(await field.inputValue(), proposal.prompts[name]);
    await field.fill(text);
    assert.equal(await button(author, '运行工作流').isDisabled(), true);
  }
  await author.reload();
  for (const [flow, node, text] of edits) {
    await select(flow, node);
    assert.equal(await field.inputValue(), text);
  }
  const compiled = await exchange(author, '编译校验', '/api/compile');
  for (const [flow, node, text] of edits) {
    const source = compiled.sent.definition;
    assert.equal(source.prompts[source.workflows[flow].nodes[node].CALL.prompt], text);
  }
  assert.notEqual(compiled.data.program_sha256, release.program_sha256);
  await button(author, '运行工作流').click();
  await label(author, 'topic').fill('提示词试运行');
  await label(author, 'material').fill('记录日期并附证据。');
  const trial = await exchange(author, '开始运行', '/api/runs');
  assert.equal(trial.sent.program_sha256, compiled.data.program_sha256);
  assert.deepEqual(trial.sent.definition, compiled.sent.definition);
  await label(author, '要求修改').fill('增加记录日期');
  const revised = await exchange(author, '要求修改', '/api/runs/' + trial.data.run_id + '/actions');
  assert.equal(revised.data.candidate.source.derived_from, trial.data.candidate.source.revision_id);
  await label(author, '要求修改').fill('注明样本范围');
  const again = await exchange(author, '要求修改', '/api/runs/' + trial.data.run_id + '/actions');
  const final = await exchange(author, '确认定稿', '/api/runs/' + trial.data.run_id + '/confirm');
  assert.deepEqual(final.data.candidate, again.data.candidate);
  await button(author, '关闭试运行').click();
  await inspectTrialTrace(trial.data.run_id, select);
  const history = await exchange(author, '应用发布', '/api/releases', 'GET');
  assert.deepEqual(history.data.releases.map(r => [r.version, r.program_sha256]), [[release.version, release.program_sha256]]);
  console.log('PASS: three edited model prompts persist across reload, compile and run as an unpublished draft.');
}

try {
  await author.goto(canvas);
  const initial = await inspectSettings();
  assert.equal(initial.configured, false, 'Use a fresh dedicated workspace.');
  await label(author, '模型服务地址').fill(endpoint);
  await label(author, '模型名称').fill('fixture-report');
  await label(author, 'API 密钥').fill(secret);
  const saved = await exchange(author, '保存配置', '/api/model');
  assert.ok(saved.data.configured && saved.data.has_api_key);
  assert.ok(!JSON.stringify(saved.data).includes(secret));
  assert.equal(saved.data.model, 'fixture-report');
  await author.getByText('已保存模型配置', { exact: true }).waitFor();
  assert.equal(await label(author, 'API 密钥').inputValue(), '');
  await button(author, '关闭模型设置').click();
  await author.reload();
  assert.equal((await inspectSettings()).revision, saved.data.revision);
  assert.equal(await label(author, 'API 密钥').inputValue(), '');
  assert.equal(await storeLeaksKey(author), false);
  await button(author, '关闭模型设置').click();
  console.log('PASS: workspace configuration persists; credentials stay out of the response and browser storage.');

  let releasesPosted = 0;
  author.on('request', r => { if (r.method() === 'POST' && new URL(r.url()).pathname === '/api/releases') releasesPosted++; });
  await button(author, '描述流程').click();
  await label(author, '流程描述').fill('先列提纲，再按提纲写报告');
  const proposal = await exchange(author, '生成草稿', '/api/parse');
  assert.ok(proposal.sent.request_key);
  assert.deepEqual(proposal.data.diagnostics, []);
  assert.equal(proposal.data.definition.workflows['write@2'].nodes.outline.next.args.outline, '$out.points');
  await button(author, '载入画布').click();
  await button(author, '打开工作流 write@2').click();
  await author.locator('[data-node-id="compose"] .node-name').click();
  assert.equal(await label(author, '调用参数 outline').inputValue(), '$outline');
  const input = label(author, '调用参数 outline');
  await input.selectOption('$in.topic');
  const rewired = (await exchange(author, '编译校验', '/api/compile')).data;
  assert.notEqual(rewired.program_sha256, proposal.data.program_sha256);
  await button(author, '运行工作流').click();
  await label(author, 'topic').fill(canvasTopic);
  await label(author, 'material').fill('实际传递内容');
  const rejected = await invalidStart(author, '开始运行', '/api/runs');
  await author.reload();
  assert.equal((await exchange(author, '编译校验', '/api/compile')).data.program_sha256, rewired.program_sha256);

  // A delayed recovery must not overwrite an author's newly typed material.
  const recovery = '**/api/runs/failed-start-inputs';
  let releaseRecovery;
  const gate = new Promise(resolve => { releaseRecovery = resolve; });
  await author.route(recovery, async route => { await gate; await route.continue(); }, { times: 1 });
  const firstRecovery = author.waitForRequest('**/api/runs/failed-start-inputs');
  await button(author, '运行工作流').click();
  await firstRecovery;
  await label(author, 'material').fill('刚刚输入的新材料');
  const received = author.waitForResponse('**/api/runs/failed-start-inputs');
  releaseRecovery();
  assert.equal((await (await received).json()).request_key, rejected.request_key);
  assert.equal(await author.getByRole('textbox', { name: 'material', exact: true }).inputValue(), '刚刚输入的新材料');
  assert.equal(await button(author, '重新生成').count(), 0);
  await button(author, '关闭试运行').click();

  // Reopening an untouched form restores all three inputs without running the model.
  await button(author, '运行工作流').click();
  await button(author, '重新生成').waitFor();
  assert.equal(await label(author, 'topic').inputValue(), canvasTopic);
  assert.equal(await author.getByRole('textbox', { name: 'material', exact: true }).inputValue(), '实际传递内容');
  assert.equal(await label(author, 'format').inputValue(), rejected.inputs.format);
  const altered = await exchange(author, '重新生成', '/api/runs');
  assert.notEqual(altered.sent.request_key, rejected.request_key);
  assert.equal(altered.data.candidate.payload, canvasTopic + '\n实际传递内容');
  await button(author, '关闭试运行').click();

  await button(author, '打开工作流 write@2').click();
  await author.locator('[data-node-id="compose"] .node-name').click();
  await input.selectOption('$outline');
  const receipt = (await exchange(author, '编译校验', '/api/compile')).data;
  assert.equal(receipt.program_sha256, proposal.data.program_sha256);
  await button(author, '运行工作流').click();
  await label(author, 'topic').fill('运行时提纲');
  await label(author, 'material').fill('收集了三份回访。');
  const preview = await exchange(author, '开始运行', '/api/runs');
  assert.equal(preview.data.status, 'waiting');
  assert.ok(preview.data.candidate.payload.includes('提纲（模型生成）：运行时提纲'));
  assert.ok(preview.sent.request_key);
  await button(author, '关闭试运行').click();
  assert.equal(releasesPosted, 0);
  await exchange(author, '应用发布', '/api/releases', 'GET');
  const { data: release } = await exchange(author, '发布当前版本', '/api/releases');
  assert.equal(release.program_sha256, receipt.program_sha256);
  assert.equal(releasesPosted, 1);
  console.log('PASS: one configured model parses an editable outline connection; trial drafting does not publish the workflow.');

  const user = await browser.newPage();
  user.on('pageerror', e => errors.push(e.message));
  await user.goto(release.url);
  const path = '/api/apps/report-assistant/v/' + release.version;
  await label(user, 'topic').fill(userTopic);
  await label(user, 'material').fill('试点客户已完成问卷。');
  const first = await recoverStart(user, path);
  assert.equal(first.status, 'waiting');
  assert.ok(first.candidate.payload.includes('提纲（模型生成）：' + userTopic));
  await editPromptsAndRun(proposal.data.definition, release);
  assert.equal(releasesPosted, 1);
  await label(user, '要求修改').fill('补充后续里程碑');
  const revised = (await exchange(user, '要求修改', path + '/runs/' + first.run_id + '/actions')).data;
  assert.notEqual(revised.binding.candidate_id, first.binding.candidate_id);
  assert.equal(revised.candidate.source.derived_from, first.binding.source_revision);
  assert.ok(revised.candidate.payload.includes('补充后续里程碑'));
  const final = (await exchange(user, '确认定稿', path + '/runs/' + first.run_id + '/confirm')).data;
  assert.deepEqual(final.candidate, revised.candidate);
  assert.equal(final.status, 'completed');
  assert.deepEqual(errors, []);
  console.log('PASS: a lost start response recovers with its original key; the released app drafts, revises and confirms.');
} finally {
  await browser.close();
}
