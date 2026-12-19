"""One clock per stand. The server persists each simulation step atomically."""
import os
from pathlib import Path
import time
from urllib.request import Request, urlopen

while True:
    start = time.monotonic()
    try:
        key = Path(os.environ['SIMULATOR_KEY_FILE']).read_text().strip()
        with urlopen(Request('http://backend:8000/api/simulator/tick', data=b'',
                             headers={'X-Simulator-Key':key}),timeout=8) as response:
            response.read()
    except Exception as exc:
        print('Ошибка такта:',exc)
    time.sleep(max(.1,1-(time.monotonic()-start)))
