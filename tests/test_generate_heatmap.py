import geopandas as gpd
import numpy as np
import pytest
from matplotlib.axes import Axes
from pyproj import Geod
from shapely.geometry import Point

from src.agents.tools.generate_heatmap import generate_heatmap

# at 60 degrees north a web mercator metre is half a metre on the ground
CENTRE = (10.0, 60.0)


@pytest.fixture
def two_sensors(tool_outputs):
    ellipsoid = Geod(ellps="WGS84")
    positions = [
        Point(*ellipsoid.fwd(*CENTRE, azimuth, 10_000)[:2]) for azimuth in (90, 270)
    ]
    gpd.GeoDataFrame({"reading": [1, 1]}, geometry=positions, crs="EPSG:4326").to_file(
        tool_outputs / "sensors.gpkg", driver="GPKG"
    )
    return "sensors.gpkg"


def test_the_kernel_is_as_wide_as_the_bandwidth_in_both_directions(
    monkeypatch, tool_outputs, two_sensors
):
    drawn = {}
    draw_image = Axes.imshow

    def record_image(axes, density, **options):
        drawn.update(density=density, extent=options["extent"])
        return draw_image(axes, density, **options)

    monkeypatch.setattr(Axes, "imshow", record_image)

    generate_heatmap(two_sensors, "Sensors", bandwidth_km=1, output_filename="heat")

    assert (tool_outputs / "heat.png").exists()
    density = drawn["density"]
    west, east, south, north = drawn["extent"]
    eastings = np.linspace(west, east, density.shape[1])
    northings = np.linspace(south, north, density.shape[0])
    row, column = np.unravel_index(density.argmax(), density.shape)
    kilometre_east = np.abs(eastings - (eastings[column] + 1000)).argmin()
    kilometre_north = np.abs(northings - (northings[row] + 1000)).argmin()
    # a gaussian falls to exp(-1/2) of its peak one bandwidth away
    expected = np.exp(-0.5)
    peak = density[row, column]
    assert density[row, kilometre_east] / peak == pytest.approx(expected, abs=0.04)
    assert density[kilometre_north, column] / peak == pytest.approx(expected, abs=0.04)


def test_a_value_column_the_layer_lacks_is_an_error(two_sensors):
    with pytest.raises(ValueError, match="no column population .* reading"):
        generate_heatmap(two_sensors, "Sensors", value_column="population")
