from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile
import numpy as np

from trackbench.backend.collada import export_dae
from trackbench.backend.road_design import resolve_width
from trackbench.backend.scene import SceneSettings
from trackbench.backend.vertical_fit import _solve, fair_profile
from trackbench.studio.roadlog import read_log
from trackbench.studio.server import _scene_settings
from trackbench.studio.preview import write_preview
from test_terrain_roadbed import build, FRAME


class RefinementTests(unittest.TestCase):
    def test_linear_solver_and_nonlinear_curvature(self):
        rng=np.random.default_rng(73)
        y=rng.normal(size=100)
        w=rng.uniform(.2,2,len(y))
        b=rng.uniform(20,300,len(y)-2)
        d=np.diff(np.eye(len(y)),2,axis=0)
        answer=np.linalg.solve(np.diag(w)+d.T@np.diag(b)@d,w*y)
        np.testing.assert_allclose(_solve(y,w,b),answer,atol=1e-9)
        s=np.arange(301)
        xy=np.stack([s,s*0],axis=1)
        h=105+.08*s-3*np.exp(-((s-120)/12)**2)
        fitted,n,err=fair_profile(xy,1,h,False,True,None)
        self.assertLess(err,.001)
        self.assertLess(max(abs(np.diff(fitted,n=2))),.005)
        self.assertLess(abs(fitted[60]-109.8),.15)
        self.assertGreater(n,1)

    def test_roadlog(self):
        data=BytesIO()
        with ZipFile(data,'w') as z:
            z.writestr('gnss.csv','t_ns,lat_deg,lon_deg,h_accuracy_m,alt_ellipsoid_m\n'+
                       ''.join(f'{i*10**9},22.{i:04},114,5,{130 if i==6 else 100}\n' for i in range(15)))
            z.writestr('pressure.csv','t_ns,pressure_hpa\n'+''.join(f'{i*10**9},1000\n' for i in range(15)))
            z.writestr('accel.csv','t_ns,x_mps2,y_mps2,z_mps2\n'+''.join(f'{i*10**9},0,0,{21 if i==6 else 9.81}\n' for i in range(15)))
        result=read_log(data.getvalue())
        self.assertEqual((result['imu_seconds'],result['barometer']),(15,15))
        self.assertLess(abs(result['points'][6][2]-100),.25)
        with self.assertRaises(ValueError):
            read_log(b'PKbad')
        with self.assertRaises(ValueError):
            read_log(b't_ns,x_mps2,y_mps2,z_mps2\n1,1,2,3')

    def test_survey_changes_mesh_and_rejects_mismatched_track(self):
        ways=[('a',[(-160,0),(160,0)],{})]
        points=[]
        for i in range(-150,151,5):
            p=FRAME.to_wgs84(i,0)
            points.append([p.lat,p.lon,300+.05*i])
        settings=SceneSettings(survey=points,fit_survey=True)
        _,scene=build(ways,lambda x,z:100.,settings)
        self.assertGreater(scene['vertical_fit']['matched_stations'],50)
        self.assertGreater(scene['elevation_comparison']['ascent_m'],10)
        self.assertAlmostEqual(scene['vertical_fit']['datum_shift_m'],200)
        with self.assertRaises(ValueError):
            build(ways,lambda x,z:100.,SceneSettings(survey=[[1,2,3]]*5,fit_survey=True))

    def test_asset_kit_and_dae(self):
        ways=[('a',[(-140,0),(140,0)],{})]
        opts=_scene_settings({'roadside_kit':True,'width_overrides':{'a':8.4}},'area')
        model,scene=build(ways,lambda x,z:200+abs(z)*1.1,opts)
        self.assertGreater(scene['roadside_assets']['rocks'],0)
        self.assertGreater(scene['roadside_assets']['reflectors'],0)
        self.assertEqual(scene['driving_width_range_m'],[8.4,8.4])
        self.assertEqual(scene['width_sections'][0]['width_source'],'manual_section')
        self.assertIn('ground_rock',[m.material for m in model.meshes])
        with TemporaryDirectory() as folder:
            out=Path(folder)/'asset.dae'
            result=export_dae(model,out)
            doc=ElementTree.parse(out)
            self.assertEqual(doc.findtext('.//{*}up_axis'),'Z_UP')
            self.assertEqual(sum(int(t.get('count')) for t in doc.findall('.//{*}triangles')),result['triangles'])
            write_preview(model,Path(folder)/'model.twview')

    def test_width_evidence(self):
        tags={'highway':'primary','lanes':'2','width':'11','parking:both':'lane','parking:both:width':'2'}
        self.assertEqual(resolve_width(tags,SceneSettings()).metres,7)
        self.assertEqual(resolve_width({**tags,'width:lanes':'3.3|3.2'},SceneSettings()).metres,6.5)
        with self.assertRaises(ValueError):
            SceneSettings(width_overrides={'a':-2})

