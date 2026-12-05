const MiB = 1024 * 1024;
export const maxFileBytes = 8 * MiB;
const maxFiles = 32;
const maxFilesBytes = 20 * MiB;
const maxUploadBytes = 32 * MiB;

export function isFileValue(value) {
  return value && typeof value === 'object' && typeof value.data === 'string' &&
    typeof value.media_type === 'string' && Object.keys(value).length === 2;
}

// Some platforms leave the MIME blank or use a vendor-specific ZIP/CBZ type.
const extensionMedia = { pdf: 'application/pdf', jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png',
  zip: 'application/zip', cbz: 'application/zip' };

export function fileListAccept(media) {
  const extensions = Object.keys(extensionMedia).filter(ext => media.includes(extensionMedia[ext]));
  return [...media, ...extensions.map(ext => '.' + ext)].join(',');
}

function selectedMedia(file, accepted) {
  if (accepted.includes(file.type)) return file.type;
  const extension = file.name?.split('.').at(-1).toLowerCase();
  const media = Object.hasOwn(extensionMedia, extension) ? extensionMedia[extension] : '';
  if (accepted.includes(media) && (!file.type || media === 'application/zip')) return media;
  return '';
}

export function fileListError(files, accepted) {
  if (!Array.isArray(files) || !files.length || files.length > maxFiles)
    return '请选择 1 至 ' + maxFiles + ' 个文件。';
  let bytes = 0;
  for (const file of files) {
    if (!selectedMedia(file, accepted)) return file.name + ' 的类型不在支持范围内。';
    if (!file.size || file.size > maxFileBytes) return file.name + ' 须为非空文件，大小最多 8 MiB。';
    bytes += file.size;
  }
  return bytes > maxFilesBytes ? '所选文件总大小超过 20 MiB。' : '';
}

export function fieldSpec(spec, types) {
  if (typeof spec !== 'string') return spec;
  return Object.hasOwn(types, spec) ? types[spec] : {};
}

export function fieldValue(values, name, spec) {
  return Object.hasOwn(values, name) ? values[name] : (spec.default ?? spec.enum?.[0] ?? (spec.list ? [] : ''));
}

export function reusableFields(specs, types, values) {
  const retained = [];
  for (const [name, declaration] of Object.entries(specs)) {
    if (!values || !Object.hasOwn(values, name)) continue;
    const spec = fieldSpec(declaration, types);
    const value = values[name];
    if (spec.list && Array.isArray(value)) {
      retained.push([name, structuredClone(value)]);
    } else if (spec.record && value && typeof value === 'object') {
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
  async function encodeFile(file, media) {
    uploadBytes += 4 * Math.ceil(file.size / 3);
    if (uploadBytes >= maxUploadBytes) throw new Error('所有文件的请求数据超过 32 MiB，请缩小文件后重试。');
    return { media_type: media, data: await base64(file) };
  }
  async function encode(fields, entries, path) {
    const result = [];
    for (const [name, declaration] of Object.entries(fields)) {
      const spec = fieldSpec(declaration, types);
      const label = [...path, name];
      let value = fieldValue(entries, name, spec);
      if (spec.list) {
        value = await Promise.all(value.map(async item => (await encode({ item: spec.list }, { item }, label)).item));
      } else if (spec.record) {
        value = await encode(spec.record, value || {}, label);
      } else if (spec.file_media) {
        if (!value?.size || value.size > maxFileBytes) {
          throw new Error(label.join('.') + ' 需要一个非空文件，大小最多 8 MiB。');
        }
        value = await encodeFile(value, spec.file_media);
      } else if (spec.files_media) {
        const error = fileListError(value, spec.files_media);
        if (error) throw new Error(label.join('.') + '：' + error);
        const files = [];
        for (const file of value) files.push(await encodeFile(file, selectedMedia(file, spec.files_media)));
        value = files;
      }
      result.push([name, value]);
    }
    return Object.fromEntries(result);
  }
  return encode(specs, values, []);
}
