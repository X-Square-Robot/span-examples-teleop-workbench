# Desktop G single-arm model

The visualizer uses the Desktop G MJCF, URDF and meshes. The model includes the left six-axis follower arm and G gripper, with the base at the world origin. Joint limits, inertias, actuator limits and finger coupling follow the original MJCF.

The visual meshes come from the URDF, except for the gripper base. It uses the simplified MJCF mesh because the original STL exceeds the triangle limit in MuJoCo 3.8.1.

The checkerboard floor is for display only. The MJCF loads meshes from the adjacent `meshes/` directory.
