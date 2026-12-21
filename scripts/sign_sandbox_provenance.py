"""Sign a FaultWeft sandbox statement with an offline Ed25519 key."""

from __future__ import annotations

import argparse
from pathlib import Path

from cryptography.hazmat.primitives import serialization

from faultweft.sandbox_provenance import public_key_fingerprint, sign_statement_file


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    sign_parser = subparsers.add_parser("sign", help="sign a canonical CI statement")
    sign_parser.add_argument("--statement", type=Path, required=True)
    sign_parser.add_argument("--archive", type=Path, required=True)
    sign_parser.add_argument("--containerfile", type=Path, required=True)
    sign_parser.add_argument("--requirements", type=Path, required=True)
    sign_parser.add_argument("--expected-commit", required=True)
    sign_parser.add_argument("--expected-run-id", required=True)
    sign_parser.add_argument("--private-key", type=Path, required=True)
    sign_parser.add_argument("--signature", type=Path, required=True)

    fingerprint_parser = subparsers.add_parser(
        "fingerprint", help="print a public Ed25519 key fingerprint"
    )
    fingerprint_parser.add_argument("--public-key", type=Path, required=True)

    args = parser.parse_args()
    if args.command == "sign":
        sign_statement_file(
            args.statement,
            args.private_key,
            args.signature,
            archive_path=args.archive,
            containerfile_path=args.containerfile,
            requirements_path=args.requirements,
            expected_commit=args.expected_commit,
            expected_run_id=args.expected_run_id,
        )
        print("Signature written; private key was not copied or displayed.")
        return 0

    public_key = serialization.load_pem_public_key(args.public_key.read_bytes())
    public_bytes = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    print(public_key_fingerprint(public_bytes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
