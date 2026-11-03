import argparse


def count(args: argparse.Namespace) -> int:
    return len(args.findings)
