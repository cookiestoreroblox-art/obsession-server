"""Local operator CLI. Does not expose an admin endpoint or start the bot."""
import argparse
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path(__file__).with_name(".env"))
import db


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate")
    generate.add_argument("--order-id", required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("key")
    args = parser.parse_args()
    db.init()
    if args.command == "generate":
        print(db.gen_key(args.order_id))
    else:
        print("revoked" if db.revoke(args.key) else "not_found")


if __name__ == "__main__":
    main()
