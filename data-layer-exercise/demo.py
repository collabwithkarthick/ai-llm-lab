"""Look up a seeded product and show its cached database read."""

import argparse
import json
import logging

from data_access import create_repository


def main() -> None:
    parser = argparse.ArgumentParser(description="Read a product through Redis cache.")
    parser.add_argument("sku", help="Product SKU, e.g. SKU-000001.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    repository = create_repository()
    try:
        product = repository.get_by_sku(args.sku)
        if product is None:
            parser.exit(1, f"Product not found: {args.sku}\n")
        print(json.dumps(product, indent=2))
        print("\nRun the same command again to read the cached result.")
    finally:
        repository.cache.close()


if __name__ == "__main__":
    main()
