"""Local owner-password setup/reset. Never reads broker credentials."""
import argparse
import getpass
import os
from pathlib import Path
import sys


def main():
    parser=argparse.ArgumentParser(description='Set/reset broker enablement password; both brokers remain disabled')
    parser.add_argument('--db',help='Existing database path; otherwise uses OIAPP_DB_PATH/configured application path')
    args=parser.parse_args()
    if args.db and not Path(args.db).expanduser().is_file():
        parser.error('Existing database not found. Start the app once, then use its exact DB path.')
    if args.db:
        os.environ['OIAPP_DB_PATH']=str(Path(args.db).expanduser().resolve())
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from oiapp.services.broker_policy import set_password
    first=getpass.getpass('New owner passphrase (12–256 characters): ')
    second=getpass.getpass('Repeat passphrase: ')
    if first!=second:
        parser.error('Passphrases did not match; nothing changed')
    try:
        set_password(first)
    except ValueError as exc:
        parser.error(str(exc))
    print('Password hash saved; current Telegram destination enrolled when configured. Schwab and ICICI access and live trading are disabled. Use Connections to enable with this password.')


if __name__=='__main__':
    main()
