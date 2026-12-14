import os

# Tests replace urllib.request.urlopen with fakes. The keep-alive connection pool (answer/net.py) would go around
# those fakes on machines without a proxy (for example GitHub Actions), so it is off for the test suite; the
# pool's own tests switch it back on.
os.environ.setdefault('NET_POOL', 'false')
