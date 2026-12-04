const MiB = 1024 * 1024;
export const maxFileBytes = 8 * MiB;
const maxUploadBytes = 32 * MiB;

export function fieldSpec(spec, types) {
  if (typeof spec !== 'string') return spec;
  return Object.hasOwn(types, spec) ? types[spec] : {};
}

export function fieldValue(values, name, spec) {
  return Object.hasOwn(values, name) ? values[name] : (spec.default ?? spec.enum?.[0] ?? '');
}

export function reusableFields(specs, types, values) {
  const retained = [];
  for (const [name, declaration] of Object.entries(specs)) {
    if (!values || !Object.hasOwn(values, name)) continue;
    const spec = fieldSpec(declaration, types);
    const value = values[name];
    if (spec.record && value && typeof value === 'object') {
      retained.push([name, reusableFields(spec.record, types, value)]);
    } else if (typeof value === 'string' && (spec.enum?.includes(value) || declaration === 'Text' || declaration === 'NonemptyText')) {
      retained.push([name, value]);
    }
  }
  return Object.fromEntries(retained);
}

async function base64(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const blocks = [];
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    blocks.push(String.fromCharCode(...bytes.subarray(offset, offset + 0x8000)));
  }
  return btoa(blocks.join(''));
}

export async function encodeFields(specs, types, values) {
  let uploadBytes = 0;
  async function encode(fields, entries, path) {
    const result = [];
    for (const [name, declaration] of Object.entries(fields)) {
      const spec = fieldSpec(declaration, types);
      const label = [...path, name];
      let value = fieldValue(entries, name, spec);
      if (spec.record) {
        value = await encode(spec.record, value || {}, label);
      } else if (spec.file_media) {
        if (!value?.size || value.size > maxFileBytes) {
          throw new Error(label.join('.') + ' 需要一个非空文件，大小最多 8 MiB。');
        }
        uploadBytes += 4 * Math.ceil(value.size / 3);
        if (uploadBytes >= maxUploadBytes) throw new Error('所有文件的请求数据超过 32 MiB，请缩小文件后重试。');
        value = { media_type: spec.file_media, data: await base64(value) };
      }
      result.push([name, value]);
    }
    return Object.fromEntries(result);
  }
  return encode(specs, values, []);
}
