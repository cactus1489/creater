"""Real raster/contain tests with generated local geometric fixtures only."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from app.editor.layout import ReelLayout
from app.editor.local_reel import OUTPUT_ROOT
from app.editor.scene_media import render_media_segments
from app.editor.script_reel import render_script
from app.planner.reel_plan import JOBS_ROOT,create_plan,save_plan


@unittest.skipUnless(os.environ.get("SUNNY_TEST_FFMPEG"),"Set SUNNY_TEST_FFMPEG for local layout raster tests")
class LayoutFFmpegTests(unittest.TestCase):
    def setUp(self):
        jobs=tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        output=tempfile.TemporaryDirectory(dir=OUTPUT_ROOT)
        self.addCleanup(jobs.cleanup); self.addCleanup(output.cleanup)
        self.jobs,self.output=Path(jobs.name),Path(output.name)
        self.ffmpeg=Path(os.environ["SUNNY_TEST_FFMPEG"])
        self.layout=ReelLayout()

    def frame(self,path):
        result=subprocess.run([str(self.ffmpeg),"-v","error","-nostdin","-ss","0.5","-i",str(path),
                               "-frames:v","1","-pix_fmt","rgb24","-f","rawvideo","pipe:1"],
                              capture_output=True,timeout=30,check=True)
        self.assertEqual(len(result.stdout),1080*1920*3)
        return result.stdout

    def test_small_image_is_not_upscaled_or_cropped(self):
        image=self.jobs/"MOCK_rectangle.ppm"
        image.write_bytes(b"P6\n400 200\n255\n"+bytes((240,60,80))*400*200)
        scratch=self.jobs/"scratch"; scratch.mkdir()
        render_media_segments([{"type":"image","path":str(image),"duration_seconds":1}],
                              self.ffmpeg,scratch,layout=self.layout)
        data=self.frame(scratch/"scene-1.mp4")
        xs=[]; ys=[]
        for p in range(0,len(data),3):
            if data[p]>180 and data[p+1]<110 and data[p+2]<150:
                pixel=p//3; xs.append(pixel%1080);ys.append(pixel//1080)
        self.assertTrue(xs)
        self.assertAlmostEqual(max(xs)-min(xs)+1,400,delta=4)
        self.assertAlmostEqual(max(ys)-min(ys)+1,200,delta=4)
        self.assertAlmostEqual((max(xs)+min(xs))/2,473,delta=3)
        self.assertAlmostEqual((max(ys)+min(ys))/2,880,delta=3)
        self.assertGreaterEqual(min(ys),self.layout.image.y)
        self.assertLess(max(ys),self.layout.image.bottom)

    def test_long_hook_and_caption_raster_stay_in_separate_boxes(self):
        plan=create_plan("아침 챙겨 먹기",24)
        text="아침의 작은 습관 하나를 함께 챙겨 보며 오늘 하루도 천천히 시작해 볼까요?"
        plan["scenes"][0].update(narration=text,subtitle=text)
        plan["hook"]=text
        plan["full_script"]="\n".join(s["narration"] for s in plan["scenes"])
        script=save_plan(plan,self.jobs/"script.json")
        report=render_script(script,str(self.ffmpeg),job_dir=self.output/"safe",allow_color_fallback=True,layout=self.layout)
        data=self.frame(Path(report["output"]))
        counts=[0,0]; outside=0
        boxes=(self.layout.title.rect,self.layout.caption.rect)
        for p in range(0,len(data),3):
            if min(data[p:p+3])>200:
                pixel=p//3;x,y=pixel%1080,pixel//1080
                matches=[box.x<=x<box.right and box.y<=y<box.bottom for box in boxes]
                if not any(matches): outside+=1
                for index,match in enumerate(matches): counts[index]+=match
        self.assertEqual(outside,0)
        self.assertTrue(all(count>100 for count in counts),counts)
        self.assertTrue(report["full_decode_passed"])


if __name__=="__main__": unittest.main()
