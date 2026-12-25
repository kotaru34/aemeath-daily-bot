import unittest
from PIL import Image, ImageDraw, ImageOps
from quality import signatures, similar, rank
from admin import caption_valid, authorized

class Tests(unittest.TestCase):
    def test_mirror(self):
        im=Image.new("RGB",(200,160),"white")
        d=ImageDraw.Draw(im)
        d.ellipse((10,20,90,120),fill="black")
        d.rectangle((120,40,180,90),fill="gray")
        self.assertTrue(similar(signatures(im),signatures(ImageOps.mirror(im))))
    def test_caption(self):
        self.assertTrue(caption_valid("日本語\n{artist}"))
        self.assertFalse(caption_valid("{artist.__class__}"))
    def test_auth(self):
        self.assertFalse(authorized({"message":{"chat":{"type":"group","id":1},"from":{"id":1}}},{1}))
    def test_rank(self):
        p={"artist":"a","score":0}
        self.assertGreater(rank(p,100,100,{}),rank(p,100,100,{"a":2}))
