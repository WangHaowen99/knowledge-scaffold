export async function downloadDrawio(api, pid, type, key, { content, xml } = {}) {
  const source = xml ?? (await api.artifactDrawio(pid, type, key, content ? { content } : {})).xml;
  if (!source || !/<(?:mxfile|mxGraphModel)\b/.test(source)) throw new Error('未取得可下载的 drawio 文件');
  const url = URL.createObjectURL(new Blob([source], { type: 'application/vnd.jgraph.mxfile' }));
  try {
    const link = document.createElement('a');
    link.href = url;
    link.download = `${String(key || 'flowchart').replace(/[\\/:*?"<>|\x00-\x1f]/g, '_')}.drawio`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
