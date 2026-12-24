/** ECharts 6 changed its default theme (palette, legend and grid spacing,
 * axis and tooltip styling). This is the "v5" theme that ECharts 6 ships in
 * echarts/theme/v5, trimmed to the components the app draws and written out
 * as a plain object: importing that file would pull the whole library in
 * and bypass the tree-shaken build. Chart.tsx registers it and every chart
 * starts from it, so anything an option does not set looks as it did on
 * ECharts 5. Colours that matter are set by the options themselves through
 * chartTheme.ts; this only fills the gaps. Source: apache/echarts
 * theme/v5.js (Apache-2.0). */
export const V5_THEME_NAME = "portfolio-v5";

export const V5_THEME = {
  "color": [
    "#5470c6",
    "#91cc75",
    "#fac858",
    "#ee6666",
    "#73c0de",
    "#3ba272",
    "#fc8452",
    "#9a60b4",
    "#ea7ccc"
  ],
  "bar": {
    "defaultBarGap": "20%",
    "select": {
      "itemStyle": {
        "borderColor": "#212121",
        "borderWidth": 1
      }
    }
  },
  "line": {
    "symbolSize": 4
  },
  "pie": {
    "radius": [
      0,
      "75%"
    ],
    "labelLine": {
      "length2": 15
    }
  },
  "timeAxis": {
    "axisLine": {
      "lineStyle": {
        "color": "#6E7079"
      }
    },
    "axisLabel": {
      "color": null
    },
    "splitLine": {
      "lineStyle": {
        "color": [
          "#E0E6F1"
        ]
      }
    },
    "splitArea": {
      "areaStyle": {
        "color": [
          "rgba(250,250,250,0.2)",
          "rgba(210,219,238,0.2)"
        ]
      }
    },
    "minorSplitLine": {
      "color": "#F4F7FD"
    }
  },
  "logAxis": {
    "axisLine": {
      "lineStyle": {
        "color": "#6E7079"
      }
    },
    "axisLabel": {
      "color": null
    },
    "splitLine": {
      "lineStyle": {
        "color": [
          "#E0E6F1"
        ]
      }
    },
    "splitArea": {
      "areaStyle": {
        "color": [
          "rgba(250,250,250,0.2)",
          "rgba(210,219,238,0.2)"
        ]
      }
    },
    "minorSplitLine": {
      "color": "#F4F7FD"
    }
  },
  "valueAxis": {
    "axisLine": {
      "lineStyle": {
        "color": "#6E7079"
      }
    },
    "axisLabel": {
      "color": null
    },
    "splitLine": {
      "lineStyle": {
        "color": [
          "#E0E6F1"
        ]
      }
    },
    "splitArea": {
      "areaStyle": {
        "color": [
          "rgba(250,250,250,0.2)",
          "rgba(210,219,238,0.2)"
        ]
      }
    },
    "minorSplitLine": {
      "color": "#F4F7FD"
    }
  },
  "categoryAxis": {
    "axisLine": {
      "lineStyle": {
        "color": "#6E7079"
      }
    },
    "axisLabel": {
      "color": null
    },
    "splitLine": {
      "lineStyle": {
        "color": [
          "#E0E6F1"
        ]
      }
    },
    "splitArea": {
      "areaStyle": {
        "color": [
          "rgba(250,250,250,0.2)",
          "rgba(210,219,238,0.2)"
        ]
      }
    },
    "minorSplitLine": {
      "color": "#F4F7FD"
    },
    "axisTick": {
      "show": true
    }
  },
  "axisPointer": {
    "lineStyle": {
      "color": "#B9BEC9"
    },
    "shadowStyle": {
      "color": "rgba(210,219,238,0.2)"
    },
    "label": {
      "backgroundColor": "auto",
      "color": "#fff"
    },
    "handle": {
      "color": "#333",
      "shadowBlur": 3,
      "shadowColor": "#aaa",
      "shadowOffsetX": 0,
      "shadowOffsetY": 2
    }
  },
  "dataZoom": {
    "borderColor": "#d2dbee",
    "borderRadius": 3,
    "backgroundColor": "rgba(47,69,84,0)",
    "dataBackground": {
      "lineStyle": {
        "color": "#d2dbee",
        "width": 0.5
      },
      "areaStyle": {
        "color": "#d2dbee",
        "opacity": 0.2
      }
    },
    "selectedDataBackground": {
      "lineStyle": {
        "color": "#8fb0f7",
        "width": 0.5
      },
      "areaStyle": {
        "color": "#8fb0f7",
        "opacity": 0.2
      }
    },
    "handleStyle": {
      "color": "#fff",
      "borderColor": "#ACB8D1"
    },
    "moveHandleStyle": {
      "color": "#D2DBEE",
      "opacity": 0.7
    },
    "textStyle": {
      "color": "#6E7079"
    },
    "brushStyle": {
      "color": "rgba(135,175,274,0.15)"
    },
    "emphasis": {
      "handleStyle": {
        "borderColor": "#8FB0F7"
      },
      "moveHandleStyle": {
        "color": "#8FB0F7",
        "opacity": 0.7
      }
    },
    "defaultLocationEdgeGap": 7
  },
  "grid": {
    "left": "10%",
    "top": 60,
    "bottom": 70,
    "borderColor": "#ccc"
  },
  "legend": {
    "top": 0,
    "bottom": null,
    "backgroundColor": "rgba(0,0,0,0)",
    "borderColor": "#ccc",
    "itemGap": 10,
    "inactiveColor": "#ccc",
    "inactiveBorderColor": "#ccc",
    "lineStyle": {
      "inactiveColor": "#ccc"
    },
    "textStyle": {
      "color": "#333"
    },
    "selectorLabel": {
      "color": "#666",
      "borderColor": "#666"
    },
    "emphasis": {
      "selectorLabel": {
        "color": "#eee",
        "backgroundColor": "#666"
      }
    },
    "pageIconColor": "#2f4554",
    "pageIconInactiveColor": "#aaa",
    "pageTextStyle": {
      "color": "#333"
    }
  },
  "tooltip": {
    "axisPointer": {
      "crossStyle": {
        "color": "#999"
      }
    },
    "textStyle": {
      "color": "#666"
    },
    "backgroundColor": "#fff",
    "borderWidth": 1,
    "defaultBorderColor": "#fff"
  }
} as const;
