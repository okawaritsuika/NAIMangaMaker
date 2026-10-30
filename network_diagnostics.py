"""Exercise packaged HTTPS setup without account data or generation charges."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import urllib.error
import urllib.request
from urllib.response import addinfourl
from unittest.mock import patch

from app_version import VERSION, GITHUB_REPOSITORY, ASSET_NAME


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def offline_checks(directory):
    from engine import probe
    from key_store import KeyStore, quota
    import updater

    account_url = 'https://image.novelai.net/user/subscription'
    release_url = 'https://api.github.com/repos/' + GITHUB_REPOSITORY + '/releases/latest'
    download_url = updater.RELEASES_URL + '/download/v99.0.0/' + ASSET_NAME
    download_body = b'MZoffline-network-diagnostic'
    account = dict(active=True, tier=3, usage=dict(percent=100),
                   trainingStepsLeft=dict(fixedTrainingStepsLeft=100, purchasedTrainingSteps=20))
    release = dict(tag_name='v99.0.0', assets=[dict(name=ASSET_NAME,
                   browser_download_url=download_url, size=len(download_body),
                   digest='sha256:' + hashlib.sha256(download_body).hexdigest())])
    calls = []

    def response(handler, request):
        calls.append((request.get_method(), request.full_url))
        if request.full_url == probe.ENDPOINT and request.get_method() == 'POST':
            data = json.loads(request.data)
            require(data['model'] == 'glm-4-6', 'Story diagnostic selected an unexpected model')
            event = dict(choices=[dict(delta=dict(content='{"ok":true}'), finish_reason='stop')])
            body = ('data: ' + json.dumps(event) + '\n\ndata: [DONE]\n').encode('utf-8')
        elif request.full_url == account_url and request.get_method() == 'GET':
            body = json.dumps(account).encode('utf-8')
        elif request.full_url == release_url and request.get_method() == 'GET':
            body = json.dumps(release).encode('utf-8')
        elif request.full_url == download_url and request.get_method() == 'GET':
            body = download_body
        else:
            raise RuntimeError('Unexpected diagnostic request')
        result = addinfourl(io.BytesIO(body), {}, request.full_url, 200)
        result.msg = 'OK'
        return result

    # Only substitute the final transport. Opener construction and its default
    # HTTPSHandler still create the real SSLContext from the packaged runtime.
    with patch.object(socket.socket, 'connect', side_effect=RuntimeError('Offline diagnostic attempted network')) as connect, \
         patch.object(socket, 'getaddrinfo', side_effect=RuntimeError('Offline diagnostic attempted DNS')) as dns, \
         patch.object(urllib.request, '_opener', None), \
         patch.object(urllib.request.HTTPSHandler, 'https_open', response):
        context = ssl.create_default_context()
        tls = dict(certificate_verification_required=context.verify_mode == ssl.CERT_REQUIRED,
                   hostname_verification=context.check_hostname)
        require(all(tls.values()), 'TLS certificate or hostname verification is disabled')

        folder = Path(directory)
        request = folder / 'request.json'
        request.write_text(json.dumps(dict(model='glm-4-6', stream=True,
            messages=[dict(role='user', content='Offline transport diagnostic')])), encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()):
            probe.generate(request, folder / 'story', 'UNUSED', api_key='offline-diagnostic-key')
        result = json.loads((folder / 'story/result.json').read_text(encoding='utf-8'))
        require(result['http_status'] == 200 and result['finish_reason'] == 'stop',
                'Story response did not complete')
        require((folder / 'story/story.txt').read_text(encoding='utf-8') == '{"ok":true}',
                'Story response could not be read')

        require(quota('offline-diagnostic-key')['anlas_total'] == 120, 'Quota lookup failed')
        store = KeyStore(path=folder / 'keys.json', encrypt=lambda value: 'offline-encrypted-fixture',
                         decrypt=lambda value: 'offline-diagnostic-key')
        added = store.add('Offline diagnostic', 'offline-diagnostic-key')
        require(len(added['keys']) == 1 and added['keys'][0]['quota']['anlas_total'] == 120,
                'Key registration failed')
        refreshed = store.refresh(added['keys'][0]['id'])
        require(refreshed['keys'][0]['error'] is None, 'Quota refresh failed')

        latest = updater.latest()
        require(latest and latest['version'] == 'v99.0.0', 'Update lookup failed')
        downloaded = updater.download(latest, folder)
        require(downloaded.read_bytes() == download_body, 'Update download validation failed')
        require(connect.call_count == 0 and dns.call_count == 0, 'Offline diagnostic used the network')
        require(len(calls) == 6, 'Expected request paths were not exercised')
        return dict(tls=tls, probes=dict(story=True, quota=True, key_registration=True, updater=True),
                    offline_transport_requests=len(calls), network_connect_calls=connect.call_count,
                    dns_calls=dns.call_count)


def online_checks():
    # These are unauthenticated GETs only. No prompts, keys, or account data are
    # loaded, and a generation endpoint is never called with POST.
    endpoints = (
        ('quota', 'https://image.novelai.net/user/subscription', {200, 401, 403}),
        ('story', 'https://text.novelai.net/oa/v1/chat/completions', {200, 400, 401, 403, 404, 405}),
        ('updater', 'https://api.github.com/repos/' + GITHUB_REPOSITORY + '/releases/latest', {200}),
    )
    results = {}
    for name, url, accepted in endpoints:
        request = urllib.request.Request(url, method='GET', headers={
            'User-Agent': 'NAIMangaMaker/' + VERSION, 'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
        require(status in accepted, name + ' returned unexpected HTTP status ' + str(status))
        results[name] = dict(tls_verified=True, http_status=status, authenticated=False)
    return results


def run(output, online=False):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(version=VERSION, frozen=getattr(sys, 'frozen', False), success=False)
    try:
        with tempfile.TemporaryDirectory(prefix='network-diagnostics-', dir=output.parent) as temporary:
            report.update(offline_checks(temporary))
        if online:
            report['online'] = online_checks()
        report['success'] = True
    except Exception as error:
        report['error'] = dict(type=type(error).__name__, message=str(error))
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if report['success'] else 1
