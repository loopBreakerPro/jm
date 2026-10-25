import math

import area_rect
import area_tri
import geometry

# 行为不变
assert abs(area_rect.circle_area(2) - math.pi * 4) < 1e-9, area_rect.circle_area(2)
assert abs(area_tri.circle_area(3) - math.pi * 9) < 1e-9
assert area_rect.rect_area(3, 4) == 12
assert area_tri.tri_area(4, 5) == 10.0
assert abs(geometry.circle_area(1) - math.pi) < 1e-9

# 重复定义确已删除，改为导入
for f in ("area_rect.py", "area_tri.py"):
    src = open(f, encoding="utf-8").read()
    assert "def circle_area" not in src, f"{f} 仍有本地定义"
    assert "from geometry import" in src or "import geometry" in src, f"{f} 未导入 geometry"

print("CHECK_OK")
