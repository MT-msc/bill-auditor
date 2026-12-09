"""Charts: the LLM only picks the chart (type, which columns, title) via structured output.
The data values always come from the real query result, never from the LLM."""

from typing import Literal

import altair as alt
import pandas as pd
from pydantic import BaseModel, Field


class ChartSpec(BaseModel):
    type: Literal["bar", "line", "pie"]
    x: str = Field(description="Result column for the x axis (or the pie slices)")
    y: str = Field(description="Numeric result column for the y axis (or the slice sizes)")
    title: str


def render_chart(result: pd.DataFrame | None, spec: ChartSpec | None) -> alt.Chart | None:
    """Draw the chart from the query result, or return None if the spec doesn't fit the data."""
    if spec is None or result is None or len(result) < 2:
        return None
    if spec.x not in result.columns or spec.y not in result.columns:
        return None
    data = pd.DataFrame({"x": result[spec.x].astype(str),
                         "y": pd.to_numeric(result[spec.y], errors="coerce")}).dropna()
    if data.empty:
        return None
    if (data.y <= 0).all():  # spending stored as negative numbers: show it as positive
        data["y"] = -data.y

    tooltip = [alt.Tooltip("x:N", title=spec.x), alt.Tooltip("y:Q", title=spec.y, format=",.2f")]
    if spec.type == "pie":
        chart = alt.Chart(data).mark_arc().encode(
            theta="y:Q", color=alt.Color("x:N", title=spec.x), tooltip=tooltip)
    elif spec.type == "line":
        chart = alt.Chart(data).mark_line(point=True).encode(
            x=alt.X("x:O", title=spec.x, sort=None), y=alt.Y("y:Q", title=spec.y), tooltip=tooltip)
    else:
        chart = alt.Chart(data).mark_bar().encode(
            x=alt.X("x:N", title=spec.x, sort=None), y=alt.Y("y:Q", title=spec.y), tooltip=tooltip)
    return chart.properties(title=spec.title)
