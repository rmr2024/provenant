"""python -m provenant.gateway --audit-log LOG -- <upstream command...>"""

import sys

from provenant.cli import main

if __name__ == "__main__":
    sys.exit(main(["gateway", *sys.argv[1:]]))
