"""合成测试客户端：读取草稿后带检查条件写入；并发测试自行保留旧标记。"""

from urllib.parse import urljoin


def draft_request(client, method, url, **kwargs):
    draft_url = urljoin(url, 'draft') if url.endswith('/submit') else url
    draft = client.get(draft_url).json().get('draft')
    body = dict(kwargs.pop('json', {}) or {})
    body['expected_draft_update_tag'] = draft.get('draft_update_tag') if draft else None
    return client.request(method, url, json=body, **kwargs)
