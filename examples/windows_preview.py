"""Desktop entry point launched by Axis-Evo.exe with redirected standard streams."""
import argparse
import os
from pathlib import Path

from .agent_workspace import serve
from web_api.updater import DesktopUpdater


def main():
    if os.name != 'nt':
        raise SystemExit('Windows Preview requires the per-user application directory')
    parser = argparse.ArgumentParser()
    parser.add_argument('state',type=Path)
    parser.add_argument('--feed-url')
    parser.add_argument('--installed-version')
    args = parser.parse_args()
    state = args.state
    network = state / 'network.json'
    assets = Path(__file__).resolve().parents[1] / 'web' / 'dist'
    updater = DesktopUpdater(state, lambda name,sha:print(f'AXIS_APPLY_UPDATE {sha} {name}',flush=True),
        feed_url=args.feed_url,installed_version=args.installed_version if args.feed_url else None)
    serve(state / 'data', network if network.exists() else None, 0, assets, desktop=True,desktop_updater=updater)


if __name__ == '__main__':
    main()
