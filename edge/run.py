"""Run one store workbench with Waitress."""
import argparse
import logging
import os

from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edge.src.multistore.config import DeviceConfig, configured_device


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="Path to the independent store device configuration.")
    parser.add_argument("--port", type=int, default=5011)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535.")
    device = DeviceConfig.read(args.config) if args.config else configured_device()
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    os.environ["YOLO_CONFIG_DIR"] = str(device.data_dir / "ultralytics")

    import torch
    from waitress import serve
    from edge.app import create_app

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    logging.basicConfig(level=logging.INFO)
    app = create_app({"EDGE_DEVICE": device})
    print(f"Store workbench: http://127.0.0.1:{args.port}/store/", flush=True)
    serve(app, host="127.0.0.1", port=args.port, threads=6)


if __name__ == "__main__":
    main()
