import unittest
from quality import commercial_reason, work_key

class ModerationTests(unittest.TestCase):
    def test_catalogue(self):
        self.assertTrue(commercial_reason("C109 冬コミお品書き"))
        self.assertTrue(commercial_reason("Aemeath","BOOTH・メロンブックスにて通販予約も開始しています"))
    def test_fanart(self):
        self.assertIsNone(commercial_reason("Aemeath C109","I will be at Comic Market",["二次創作","エイメス"]))
    def test_album(self):
        self.assertEqual(work_key({"key":"pixiv:153695301:1"}),"pixiv:153695301")
        self.assertEqual(work_key({"key":"danbooru:1","url":"https://www.pixiv.net/artworks/153695301"}),"pixiv:153695301")

    def test_custom_rule(self):
        from quality import custom_reason
        self.assertTrue(custom_reason({"title":"ＡＥＭＥＡＴＨ SALE"},["aemeath sale"]))
        self.assertIsNone(custom_reason({"title":"Fan art"},["sale"]))

    def test_pixiv_page_policy(self):
        from quality import pixiv_reason
        base={"source":"pixiv","tags":["エイメス"],"page_count":1}
        self.assertIsNone(pixiv_reason(base))
        for count in (None,0,2,10,"1",True):
            self.assertTrue(pixiv_reason(dict(base,page_count=count)))
        self.assertTrue(pixiv_reason({"source":"pixiv","tags":["Aemeath"]}))
        self.assertTrue(pixiv_reason(dict(base,tags=["not Aemeath"])))
        self.assertIsNone(pixiv_reason({"source":"danbooru"}))
