import hashlib, unittest
from app import Api, Check, RateLimiter
H = hashlib.sha256(b"s3cret").hexdigest()
class T(unittest.TestCase):
    def api(self): return Api(H, RateLimiter(2, 60))
    def test_ok(self): self.assertEqual(self.api().handle("s3cret","a",[Check("db",True,10)])[0],200)
    def test_auth(self): self.assertEqual(self.api().handle("bad","a",[])[0],401)
    def test_rate(self):
        a=self.api(); a.handle("s3cret","a",[],0); a.handle("s3cret","a",[],1)
        self.assertEqual(a.handle("s3cret","a",[],2)[0],429)
        self.assertEqual(a.handle("s3cret","a",[],61)[0],200)
    def test_failed_503(self):
        code,body=self.api().handle("s3cret","a",[Check("db",False,5),Check("web",True,20)])
        self.assertEqual((code,body["failed"]),(503,["db"]))
    def test_empty(self): self.assertEqual(self.api().handle("s3cret","a",[])[1]["p95_ms"],0)
if __name__=="__main__": unittest.main()
