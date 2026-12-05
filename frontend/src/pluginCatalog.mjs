import { insertCallOnEdge, isTextModel } from './graph.mjs';

export const statusLabel = {
  bound: '已绑定',
  unbound: '缺少绑定',
  incompatible: '契约不兼容',
  unavailable: '实现不可用',
};

export function sameValue(left, right) {
  if (Object.is(left, right)) return true;
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length &&
    keys.every((key) => Object.hasOwn(right, key) && sameValue(left[key], right[key]))
  );
}

export function compatiblePlugin(def, alias, plugin) {
  const declared = Object.hasOwn(def.resources, alias) ? def.resources[alias] : undefined;
  for (const [name, type] of Object.entries(plugin.types)) {
    if (Object.hasOwn(def.types, name) && !sameValue(def.types[name], type)) return false;
    if (declared && !Object.hasOwn(def.types, name)) return false;
  }
  return (
    !declared ||
    (declared.kind === 'plugin' &&
      declared.interface === plugin.interface &&
      (isTextModel(declared) || (sameValue(declared.inputs, plugin.inputs) && declared.output === plugin.output)) &&
      declared.usage === plugin.usage &&
      plugin.effects.every((effect) => declared.effects.includes(effect)))
  );
}

// The definition describes what it needs. Only the server can report an installed
// implementation and its workspace binding. Unsatisfied source nodes remain editable.
export function workspaceResources(def, catalog) {
  const byAlias = new Map();
  for (const plugin of catalog.plugins) {
    for (const alias of plugin.bindings) byAlias.set(alias, plugin);
  }
  const aliases = new Set([
    ...Object.keys(def.resources),
    ...Object.keys(catalog.resources),
    ...byAlias.keys(),
  ]);
  const result = new Map();
  for (const alias of aliases) {
    const contract = Object.hasOwn(def.resources, alias) ? def.resources[alias] : undefined;
    if (contract?.kind === 'core.text') {
      result.set(alias, { alias, kind: 'core.text', name: '基础文本模型', status: 'bound' });
      continue;
    }
    const manifest = byAlias.get(alias);
    const server = Object.hasOwn(catalog.resources, alias) ? catalog.resources[alias] : undefined;
    const status = manifest
      ? !compatiblePlugin(def, alias, manifest)
        ? 'incompatible'
        : server?.status || 'bound'
      : server?.status === 'incompatible' || server?.status === 'unavailable'
        ? server.status
        : 'unbound';
    result.set(alias, {
      alias,
      kind: 'plugin',
      status,
      manifest,
      name: manifest?.name || server?.name || alias,
      interface: contract?.interface || manifest?.interface || server?.interface,
    });
  }
  return result;
}

export function insertWorkspaceCall(def, flow, locator, target, resources) {
  if (Object.hasOwn(def.workflows, target)) return insertCallOnEdge(def, flow, locator, target);
  const item = resources.get(target);
  if (item?.status !== 'bound' || !item.manifest)
    throw new Error('该调用缺少兼容的工作空间绑定，请刷新插件。');
  if (Object.hasOwn(def.resources, target)) return insertCallOnEdge(def, flow, locator, target);
  const manifest = item.manifest;
  const prepared = structuredClone(def);
  for (const [name, type] of Object.entries(manifest.types)) {
    if (Object.hasOwn(prepared.types, name) && !sameValue(prepared.types[name], type))
      throw new Error('插件类型与当前定义冲突：' + name);
  }
  prepared.types = { ...prepared.types, ...structuredClone(manifest.types) };
  prepared.resources = {
    ...prepared.resources,
    [target]: {
      kind: 'plugin',
      interface: manifest.interface,
      ...(isTextModel(manifest) ? {} : { inputs: { ...manifest.inputs }, output: manifest.output }),
      effects: [...manifest.effects],
      usage: manifest.usage,
    },
  };
  // New calls remain subject to the author's declared workflow/partition effect ceilings.
  return insertCallOnEdge(prepared, flow, locator, target);
}

export function missingBindings(def, compiled, inputs, resources) {
  const contract = def.workflows[def.application.entry].inputs;
  const partition = compiled?.requirements?.find(({ inputs: frozen }) =>
    Object.entries(frozen).every(([name, value]) => inputs[name] === value),
  );
  const aliases =
    partition?.required_resources ??
    Object.entries(contract).flatMap(([name, input]) => input.requires?.[inputs[name]] || []);
  return [...new Set(aliases)].filter(
    (alias) => def.resources[alias]?.kind === 'plugin' && resources.get(alias)?.status !== 'bound',
  );
}

export function suggestedAlias(def, catalog, plugin) {
  const occupied = new Set(catalog.plugins.flatMap((p) => p.bindings));
  const match = Object.keys(def.resources).find(
    (alias) => !occupied.has(alias) && compatiblePlugin(def, alias, plugin),
  );
  if (match) return match;
  const stem = plugin.id.replace(/[^A-Za-z0-9_]/g, '_').replace(/^[^A-Za-z_]/, '_$&');
  let alias = stem;
  let suffix = 2;
  while (occupied.has(alias) || Object.hasOwn(def.resources, alias)) alias = stem + '_' + suffix++;
  return alias;
}
