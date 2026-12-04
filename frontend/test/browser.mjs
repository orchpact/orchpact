// Real browser acceptance. Run against a local canvas with a dedicated PostgreSQL database.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { chromium } from 'playwright';

const url = process.env.CANVAS_URL ?? 'http://127.0.0.1:8765/';
const screenshots = process.env.CANVAS_SCREENSHOTS;
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, acceptDownloads: true });
page.setDefaultTimeout(10_000);
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
const button = (name) => page.getByRole('button', { name, exact: true });
const label = (name) => page.getByLabel(name, { exact: true });
const wide = { width: 1600, height: 1000 };

async function shot(name) {
  if (!screenshots) return;
  await mkdir(screenshots, { recursive: true });
  await page.screenshot({ path: path.join(screenshots, name + '.png'), animations: 'disabled' });
}

async function centered() {
  // fitView animates after node size/viewport changes. Wait for a settled transform.
  await button('适应画布').click();
  await page.evaluate(
    () =>
      new Promise((resolve) => {
        const element = document.querySelector('.react-flow__viewport');
        let last = '',
          still = 0;
        function sample() {
          const transform = getComputedStyle(element).transform;
          still = transform === last ? still + 1 : 0;
          last = transform;
          if (still >= 12) resolve();
          else requestAnimationFrame(sample);
        }
        requestAnimationFrame(sample);
      }),
  );
}

async function editEdge(name) {
  await button('连线').click();
  await button('编辑连线 ' + name).click();
}

async function submitForm(name, apiPath) {
  const [response] = await Promise.all([
    page.waitForResponse(
      (res) => new URL(res.url()).pathname === apiPath && res.request().method() === 'POST',
    ),
    button(name).click(),
  ]);
  return {
    status: response.status(),
    body: await response.json(),
    request: response.request().postDataJSON(),
  };
}

async function successful(name, apiPath) {
  const exchange = await submitForm(name, apiPath);
  assert.equal(exchange.status, 200, JSON.stringify(exchange.body));
  return exchange;
}

async function downloadDocx() {
  const [download] = await Promise.all([page.waitForEvent('download'), button('下载 Word').click()]);
  assert.match(download.suggestedFilename(), /\.docx$/);
  const bytes = await readFile(await download.path());
  // Use Python's standard library to inspect the downloaded ZIP and Word XML.
  const paragraphs = JSON.parse(
    execFileSync(
      process.env.PYTHON ?? 'python3',
      [
        '-c',
        [
          'import io, json, sys, zipfile, xml.etree.ElementTree as ET',
          'with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as doc:',
          '    root = ET.fromstring(doc.read("word/document.xml"))',
          'w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"',
          'print(json.dumps(["".join(p.itertext()) for p in root.iter(w + "p")]))',
        ].join('\n'),
      ],
      { input: bytes, encoding: 'utf8' },
    ),
  );
  return { bytes, paragraphs };
}

try {
  await page.goto(url);
  await page.locator('[data-node-id="start"]').waitFor();
  await page.locator('[data-node-id="render"]').waitFor();
  await page.locator('[data-node-id="rewrite"]').waitFor();
  await centered();
  await shot('01-canvas-wide');
  if (screenshots) {
    await page.setViewportSize({ width: 760, height: 900 });
    await centered();
    await shot('02-canvas-compact');
    await page.setViewportSize(wide);
    await centered();
  }

  for (const [flow, entry] of [
    ['write@2', 'compose'],
    ['revise@2', 'edit'],
    ['report@3', 'start'],
  ]) {
    await button('打开工作流 ' + flow).click();
    await page.locator('[data-node-id="' + entry + '"]').waitFor();
  }
  const initial = await successful('编译校验', '/api/compile');
  assert.equal(initial.body.instruction_count, 13);

  // Place both a plugin and a pinned workflow on the actual graph, then remove each
  // pass-through call through the canvas and verify its source round-trips exactly.
  for (const target of ['word', 'write@2']) {
    await editEdge('choose.docx → render');
    await label('调用资源').selectOption(target);
    await button('插入调用').click();
    const inserted = await successful('编译校验', '/api/compile');
    assert.equal(inserted.body.instruction_count, 14);
    const nodes = inserted.request.definition.workflows['report@3'].nodes;
    const added = nodes.choose.cases.docx.to;
    assert.equal(nodes[added].CALL.target, target);
    assert.equal(nodes[added].next.to, 'render');
    await page.locator('[data-node-id="' + added + '"]').waitFor();
    await button('移除下游调用').click();
    const removed = await successful('编译校验', '/api/compile');
    assert.equal(removed.body.program_sha256, initial.body.program_sha256);
  }

  // A locally compatible draft port wired to the wrong format's preview.
  await editEdge('choose.docx → render');
  await label('目标节点').selectOption('wait_text');
  assert.equal(await button('运行工作流').isDisabled(), true);
  const invalid = await submitForm('编译校验', '/api/compile');
  assert.equal(invalid.status, 422);
  assert.deepEqual(invalid.body.diagnostics[0].edge, {
    workflow: 'report@3',
    node: 'choose',
    branch: 'docx',
    target: 'wait_text',
  });
  await page.locator('[data-testid="edge-choose-docx"].invalid').waitFor();
  await page.getByRole('alert').filter({ hasText: 'Accepted<WordCandidate>' }).waitFor();
  assert.equal(await button('运行工作流').isDisabled(), true);
  await shot('03-wrong-edge');
  await label('目标节点').selectOption('render');

  // Break just one of the two parameters on the edge from the Word plugin.
  await editEdge('render.next → wait_word');
  await label('输入端口 file').selectOption('$draft.body');
  const portError = await submitForm('编译校验', '/api/compile');
  assert.equal(portError.status, 422);
  assert.equal(portError.body.diagnostics[0].edge.port, 'file');
  const markedPort = page.locator('[data-testid="edge-render-next"].invalid .react-flow__edge-path');
  // A horizontal SVG path has zero height even though its stroke is visible.
  await markedPort.waitFor({ state: 'attached' });
  assert.equal(
    await markedPort.evaluate((el) => {
      const sample = document.createElement('span');
      sample.style.color = 'var(--op-danger-fg)';
      document.body.append(sample);
      const expected = getComputedStyle(sample).color;
      sample.remove();
      return getComputedStyle(el).stroke === expected;
    }),
    true,
  );
  await page.locator('.field-invalid select[aria-label="输入端口 file"]').waitFor();

  // Restore it by physically dragging the Word CALL result to the AWAIT file input.
  await button('端口接线').click();
  await centered();
  const source = label('render 输出 $out');
  const dest = label('wait_word 输入 file');
  await source.dragTo(dest, { steps: 20 });
  assert.equal(
    await label('输入端口 file').inputValue(),
    '$out',
    'the pointer gesture must edit the definition',
  );
  await button('端口接线').click();

  // Change a valid plugin argument. The resulting DOCX must prove this edited definition ran.
  await page.locator('[data-node-id="render"] .node-name').click();
  await label('调用参数 title').selectOption('$in.topic');
  const published = await successful('编译校验', '/api/compile');
  assert.notEqual(published.body.program_sha256, initial.body.program_sha256);
  const edited = published.request.definition.workflows['report@3'].nodes;
  assert.deepEqual(edited.render.next.args, { draft: '$draft', file: '$out' });
  assert.equal(edited.render.CALL.args.title, '$in.topic');

  const topic = '连接验证：阶段报告';
  await button('运行工作流').click();
  await label('报告主题').fill(topic);
  await label('参考材料').fill('导入和导出已经通过测试。');
  await label('交付格式').selectOption('docx');
  const started = await successful('开始运行', '/api/runs');
  assert.equal(started.request.program_sha256, published.body.program_sha256);
  assert.deepEqual(started.request.definition, published.request.definition);
  const first = started.body;
  assert.equal(first.status, 'waiting');
  const endpoint = '/api/runs/' + first.run_id + '/actions';
  const note = '补充验收边界';
  await label('修改意见').fill(note);
  const revised = await successful('提交修改', endpoint);
  assert.deepEqual(revised.request.binding, first.binding);
  assert.notEqual(revised.body.binding.candidate_id, first.binding.candidate_id);
  assert.equal(revised.body.candidate.source.derived_from, first.binding.source_revision);
  await page.getByText('稿件 ' + revised.body.binding.candidate_id.slice(0, 8), { exact: true }).waitFor();
  const preview = await downloadDocx();
  assert.equal(preview.paragraphs[0], topic);
  assert.equal(await page.locator('dialog .paper h3').innerText(), preview.paragraphs[0]);
  assert.notEqual(preview.paragraphs[0], revised.body.candidate.source.value.title);
  assert.ok(preview.paragraphs.join('\n').includes(note));
  const delivery = await successful('确认交付', '/api/runs/' + first.run_id + '/confirm');
  assert.deepEqual(delivery.request.binding, revised.body.binding);
  assert.deepEqual(delivery.body.binding, revised.body.binding);
  assert.equal(delivery.body.status, 'completed');
  await page.getByText('交付已验收', { exact: true }).waitFor();
  const final = await downloadDocx();
  assert.equal(createHash('sha256').update(final.bytes).digest('hex'), delivery.body.binding.payload_sha256);
  assert.deepEqual(final.bytes, preview.bytes);
  await shot('04-confirmed-delivery');
  assert.deepEqual(errors, []);
  console.log(
    'PASS: browser wiring, edge/port diagnostics, compilation, Word revision and confirmed download.',
  );
} catch (error) {
  await shot('failed').catch(() => {});
  throw error;
} finally {
  await browser.close();
}
