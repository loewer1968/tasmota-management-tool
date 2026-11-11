"""Run the Tasmota Management Tool with ``python -m tasmota_management_tool``."""

import logging

from .app import ManagementToolApp, configure_logging


def main():
    log_path = configure_logging()
    logging.info("Logdatei: %s", log_path)
    ManagementToolApp().mainloop()


if __name__ == "__main__":
    main()
