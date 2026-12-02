import io
import unittest
from unittest.mock import patch
from PIL import Image
import render


class RotationLayoutTests(unittest.TestCase):
    def test_full_names_have_gaps_between_adjacent_cells(self):
        names=['Fred VanVleet','Michael Jordan','Duncan Robinson','Robert Covington','Moses Malone']
        segments=[{'minutes':12,'positions':{pos:{'nickname':name,'player':name}
                   for pos,name in zip(render.POSITIONS,names)}}]
        totals=render.compute_player_totals(names,segments)
        cells=[]
        original=render._draw_centered
        def capture(draw,text,cx,y,font,fill):
            if text in names:
                box=draw.textbbox((0,0),text,font=font)
                width=box[2]-box[0]
                cells.append((cx-width/2,cx+width/2))
            original(draw,text,cx,y,font,fill)
        with patch.object(render,'_draw_centered',side_effect=capture):
            png=render.render_rotation_card('Rotation test',{'bg':'#236044','accent':'#7dd9e5','text':'#ffffff'},totals,segments)
        self.assertEqual(len(cells),5)
        for left,right in zip(cells,cells[1:]):
            self.assertGreaterEqual(right[0]-left[1],20)
        image=Image.open(io.BytesIO(png))
        self.assertGreaterEqual(cells[0][0],32)
        self.assertLessEqual(cells[-1][1],image.width-32)
