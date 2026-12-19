"""cadkit 自包含的 STEP 读写与几何度量，不依赖任何外部技能目录。

为什么不用 pdf-to-step-ocp 的 step_export：
  插件要跨机分发，目标机器上不一定装了那个技能；cadkit 必须自带这几十行。
"""
from __future__ import annotations
import sys
sys.dont_write_bytecode = True

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

DEFAULT_UNIT = "MM"
DEFAULT_SCHEMA = "AP214IS"


def count(shape, kind):
    ex = TopExp_Explorer(shape, kind)
    n = 0
    while ex.More():
        n += 1
        ex.Next()
    return n


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def read_step(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise RuntimeError(f"STEP 读取失败：{path}")
    if reader.TransferRoots() <= 0:
        raise RuntimeError(f"STEP TransferRoots 失败：{path}")
    return reader.OneShape()


def export_step(shape, path, unit=DEFAULT_UNIT, schema=DEFAULT_SCHEMA):
    from pathlib import Path
    Interface_Static.SetCVal_s("write.step.unit", unit)
    Interface_Static.SetCVal_s("write.step.schema", schema)
    writer = STEPControl_Writer()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone:
        raise RuntimeError(f"STEP Transfer 失败：{path}")
    if writer.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError(f"STEP Write 失败：{path}")
    return path


def optimal_bounds(shape):
    """精确包围盒。禁止换成 BRepBndLib.Add_s：它按未裁剪 UV 矩形取界，
    对倾斜孔/曲面实测虚胖 4.33 mm（板厚仅 8 mm），会误杀正确件。"""
    box = Bnd_Box()
    box.SetGap(0.0)
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    v = box.Get()
    return {"min": [float(v[0]), float(v[1]), float(v[2])],
            "max": [float(v[3]), float(v[4]), float(v[5])]}


def evidence(shape):
    shells = []
    ex = TopExp_Explorer(shape, TopAbs_SHELL)
    while ex.More():
        shells.append(bool(BRep_Tool.IsClosed_s(TopoDS.Shell_s(ex.Current()))))
        ex.Next()
    return {
        "valid": bool(BRepCheck_Analyzer(shape).IsValid()),
        "volumeMm3": volume(shape),
        "boundsMm": optimal_bounds(shape),
        "solids": count(shape, TopAbs_SOLID),
        "faces": count(shape, TopAbs_FACE),
        "shellCount": len(shells),
        "allShellsClosed": bool(shells) and all(shells),
    }
