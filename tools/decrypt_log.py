r"""Read an encrypted local session log on the same Windows account that recorded it.

Usage:
  python tools\decrypt_log.py sessions\20261201_101500_ABCD-EFGH\events.jsonl.gz.enc [--out events.jsonl]
Without --out the events are printed. The key is sessions\.log.key (protected by Windows DPAPI).
"""
import argparse, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from capture.session_log import read_session_log

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('path'); ap.add_argument('--out'); ap.add_argument('--sessions-dir')
    args = ap.parse_args()
    events = read_session_log(args.path, args.sessions_dir)
    text = '\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n'
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as f: f.write(text)
        print(f'{len(events)} events written to {args.out}')
    else:
        sys.stdout.write(text)

if __name__ == '__main__':
    main()
