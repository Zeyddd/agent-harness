"""Search the public, date-bounded HN and GitHub APIs for discussion evidence."""
import argparse
import datetime
import json
import os
import ssl
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def hackernews(topic, start, end):
    from lib.hackernews import search_hackernews, parse_hackernews_response
    response = search_hackernews(topic, start, end, 'quick')
    if response.get('error'):
        raise RuntimeError(response['error'])
    return parse_hackernews_response(response, topic)


def github(topic, start, end):
    params = urlencode({'q': f'{topic} is:issue created:{start}..{end}', 'sort': 'comments', 'per_page': 12})
    req = Request('https://api.github.com/search/issues?' + params, headers={'User-Agent': 'last30days-public-research', 'Accept': 'application/vnd.github+json'})
    with urlopen(req, timeout=15) as stream:
        payload = json.load(stream)
    return [{'title': x['title'], 'url': x['html_url'], 'date': x['created_at'][:10], 'comments': x['comments']} for x in payload['items']]


def main():
    if 'SSL_CERT_FILE' not in os.environ and not ssl.get_default_verify_paths().cafile:
        candidates = [Path('/etc/ssl/cert.pem'), Path('/etc/ssl/certs/ca-certificates.crt')]
        try:
            import certifi
            candidates.append(Path(certifi.where()))
        except ImportError:
            pass
        for bundle in candidates:
            if bundle.is_file():
                os.environ['SSL_CERT_FILE'] = str(bundle)
                break
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('topic')
    args = parser.parse_args()
    today = datetime.datetime.now(datetime.timezone.utc).date()
    dates = (str(today - datetime.timedelta(days=29)), str(today))
    result = {'start': dates[0], 'end': dates[1], 'sources': {}}
    with ThreadPoolExecutor(2) as pool:
        searches = {source: pool.submit(fn, args.topic, *dates) for source, fn in [('hackernews', hackernews), ('github', github)]}
        for source, future in searches.items():
            try:
                items = future.result()
                result['sources'][source] = {'status': 'ok' if items else 'no-results', 'items': items}
            except Exception as error:
                result['sources'][source] = {'status': 'error', 'detail': str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if all(s['status'] == 'error' for s in result['sources'].values()) else 0


if __name__ == '__main__':
    sys.exit(main())
