"""Check whether a site extends beyond its Stage A analysis boundary."""

import json
from pathlib import Path
from shapely.geometry import shape
from shapely.ops import unary_union


def read_plot_boundary(data_dir):
    """Read the same plot-boundary GeoJSON convention as Stage A, if available."""
    if not data_dir:
        return None
    files = sorted(Path(data_dir).glob('*boundary*.geojson'))
    if not files:
        return None
    obj = json.loads(files[0].read_text(encoding='utf-8'))
    shapes = [shape(f['geometry']) for f in obj.get('features', []) if f.get('geometry')]
    return unary_union(shapes) if shapes else None


def read_data_extent(data_dir):
    """Read the requested GIS export extent, if recorded by the exporter."""
    path = Path(data_dir) / 'data_extent.geojson' if data_dir else None
    if path is None or not path.is_file():
        return None
    obj = json.loads(path.read_text(encoding='utf-8'))
    shapes = [shape(f['geometry']) for f in obj.get('features', []) if f.get('geometry')]
    return unary_union(shapes) if shapes else None


def outside_site_limit_area(site_m, plot_m, data_m=None):
    """Area outside the 500 m site limit, in square metres.

    Older exports have no extent file; reconstruct the nominal margin from
    the original plot. This does not imply GIS data was exported there.
    """
    if data_m is not None and not data_m.is_empty:
        limit = data_m
    elif plot_m is not None and not plot_m.is_empty:
        limit = plot_m.buffer(500, join_style=2)
    else:
        raise ValueError('The plot and 500 m limit are unavailable; the site boundary cannot be checked.')
    return site_m.difference(limit).area


def assess_site_coverage(site_m, plot_m, data_m=None):
    """Return coverage status; the caller supplies both geometries in local metres."""
    if plot_m is None or plot_m.is_empty:
        return {'status': 'unknown', 'outside_area_m2': None,
                'message': 'The original analysis boundary is unavailable; site coverage could not be checked.'}
    outside = site_m.difference(plot_m).area
    # One square metre suppresses projection/overlay slivers, not meaningful extensions.
    outside_data = site_m.difference(data_m).area if data_m is not None and not data_m.is_empty else None
    if outside_data is not None and outside_data > 1.0:
        return {'status': 'outside_data_extent', 'outside_area_m2': round(outside, 1),
                'outside_data_area_m2': round(outside_data, 1),
                'message': 'This site extends beyond the requested GIS data extent. Data for the outside area is not established; review and obtain it before relying on the site analysis.'}
    if outside > 1.0 and outside_data is not None:
        return {'status': 'outside_plot_inside_data_extent', 'outside_area_m2': round(outside, 1),
                'outside_data_area_m2': 0.0,
                'message': 'This site extends beyond the original plot but lies within the requested GIS data extent. The outside area was not scored as part of the original plot; check individual dataset coverage.'}
    if outside > 1.0:
        return {'status': 'outside_analyzed_plot', 'outside_area_m2': round(outside, 1),
                'outside_data_area_m2': None,
                'message': 'This site extends beyond the analyzed plot; the GIS data extent is not recorded. Verify coverage and analyze the outside area.'}
    return {'status': 'inside_analyzed_plot', 'outside_area_m2': 0.0,
            'outside_data_area_m2': round(outside_data, 1) if outside_data is not None else None, 'message': ''}
