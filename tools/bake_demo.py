"""Rebuild offline demo frames with MuJoCo 3.8.1 and Pillow (authoring only)."""
import argparse
import json
from math import cos, pi
from pathlib import Path
from xml.etree import ElementTree as ET

import mujoco
from PIL import Image

MODEL = Path(__file__).resolve().parents[1] / "web/models/desktop_g/desktop_g.xml"


def wrist_scene():
    tree = ET.parse(MODEL)
    root = tree.getroot()
    root.find("compiler").set("meshdir", str(MODEL.parent / "meshes"))
    world = root.find("worldbody")
    world.remove(world.find("body[@mocap='true']"))
    # The source model has no wrist-camera calibration. This camera is for the demo.
    wrist = world.find(".//body[@name='left_arm_link6']")
    ET.SubElement(wrist, "camera", name="demo_wrist", pos=".105 0 .054",
                  xyaxes="0 -1 0 .48 0 .88", fovy="62")
    floor = world.find("geom[@name='display_floor']")
    del floor.attrib["material"]
    floor.set("rgba", ".78 .80 .79 1")

    def box(pos, size, color):
        ET.SubElement(world, "geom", type="box", pos=pos, size=size, rgba=color,
                      contype="0", conaffinity="0")

    box(".66 .04 .004", ".36 .30 .006", ".26 .36 .37 1")
    box(".66 .04 .011", ".347 .287 .002", ".67 .78 .76 1")
    for x in (.37,.95):
        for y in (-.20,.28):
            box(f"{x} {y} .014", ".020 .002 .001", ".28 .46 .46 1")
            box(f"{x} {y} .014", ".002 .020 .001", ".28 .46 .46 1")
    box(".51 .09 .039", ".030 .025 .025", ".92 .36 .12 1")
    ET.SubElement(world, "geom", type="cylinder", pos=".68 -.06 .035",
                  size=".025 .022", rgba=".82 .53 .15 1", contype="0", conaffinity="0")
    return mujoco.MjModel.from_xml_string(ET.tostring(root, encoding="unicode"))


def trajectory(startup):
    # Include a stationary arm with each demonstrated jaw opening so homing
    # can preserve the jaws and the matching wrist image at any point.
    home = [0.0] * 6
    poses = []
    anchors = [home+[0.0], list(startup), [.20,1.12,-1.23,.72,.15,.10,.88],
               [-.22,.92,-1.20,.50,-.10,-.10,.40], home+[.88]]
    for start, end in zip(anchors, anchors[1:]):
        for i in range(16):
            t = (1 - cos(i*pi/16)) / 2
            q = [a + t*(b-a) for a,b in zip(start,end)]
            q[-1] = round(q[-1] / .08) * .08
            poses.append(q)
    poses.extend(home+[i*.08] for i in range(11,-1,-1))
    return poses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=True)
    model = wrist_scene()
    data = mujoco.MjData(model)
    startup = model.key("startup").qpos[:7]
    poses = trajectory(startup)
    opts = mujoco.MjvOption()
    opts.geomgroup[3] = 0
    with mujoco.Renderer(model, height=320, width=480) as renderer:
        for i, q in enumerate(poses):
            data.qpos[:7] = q
            for j, finger in enumerate(("left", "right")):
                coefficients = model.eq_data[j,:5]
                data.joint("left_arm_gripper_"+finger+"_joint").qpos[0] = sum(
                    c*q[-1]**k for k,c in enumerate(coefficients))
            mujoco.mj_forward(model, data)
            renderer.update_scene(data, camera="demo_wrist", scene_option=opts)
            Image.fromarray(renderer.render()).save(output / f"{i:02d}.jpg", quality=86)
    (output / "poses.json").write_text(json.dumps({"startup_frame":16,"poses":poses}))
    print(f"{len(poses)} paired samples written to {output}")


if __name__ == "__main__":
    main()
