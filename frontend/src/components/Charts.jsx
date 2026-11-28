import { useEffect, useRef } from 'react'

import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([
  PieChart,
  BarChart,
  LineChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
])

// 与 styles.css 里的变量对应：青绿为主，胭脂只用于"超出"，姜黄用于"待确认"
export const CHART_COLORS = ['#00bfff', '#ff69b4', '#ffdd00', '#38d15a', '#ff2d55', '#7b4dff', '#00d1b2', '#ff8c00', '#2b2b2b']

const BASE_TEXT = { color: '#000000', fontSize: 12, fontWeight: 600 }

/**
 * 一个很薄的 ECharts 包装：
 * - option 变了就 setOption
 * - 容器尺寸变了就 resize（手机端会经常变）
 * - 卸载时 dispose，避免内存泄漏
 * 没有数据时由调用方决定是否渲染（这里不做空态判断，避免把"空"画成一条假线）。
 */
export function Chart({ option, height = 240, ariaLabel = '' }) {
  const containerRef = useRef(null)
  const chartRef = useRef(null)

  useEffect(() => {
    if (!containerRef.current) return undefined
    const chart = echarts.init(containerRef.current, null, { renderer: 'canvas' })
    chartRef.current = chart
    const observer =
      typeof ResizeObserver === 'undefined'
        ? null
        : new ResizeObserver(() => chart.resize())
    if (observer) observer.observe(containerRef.current)
    return () => {
      if (observer) observer.disconnect()
      chart.dispose()
      chartRef.current = null
    }
  }, [])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart || !option) return
    chart.setOption(option, true)
  }, [option])

  return (
    <div
      ref={containerRef}
      className="chart"
      style={{ height }}
      role="img"
      aria-label={ariaLabel}
    />
  )
}

export function pieOption({ data, total }) {
  return {
    color: CHART_COLORS,
    tooltip: {
      trigger: 'item',
      formatter: (params) => {
        const pct = total > 0 ? ((params.value / total) * 100).toFixed(1) : '0.0'
        return `${params.name}<br/>${(params.value / 100).toFixed(2)} 元 · ${pct}%`
      },
      textStyle: BASE_TEXT,
      backgroundColor: '#ffffff',
      borderColor: '#000000',
  borderWidth: 3,
    },
    legend: {
      type: 'scroll',
      bottom: 0,
      itemWidth: 10,
      itemHeight: 10,
      textStyle: BASE_TEXT,
    },
    series: [
      {
        type: 'pie',
        radius: ['52%', '76%'],
        center: ['50%', '44%'],
        avoidLabelOverlap: true,
        itemStyle: { borderColor: '#000000', borderWidth: 3 },
        label: { show: false },
        emphasis: { label: { show: false } },
        data: data.map((item) => ({ name: item.name, value: item.value })),
      },
    ],
  }
}

export function lineOption({ dates, values }) {
  return {
    color: [CHART_COLORS[0]],
    grid: { left: 8, right: 12, top: 16, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      formatter: (params) => {
        const point = params[0]
        return `${point.axisValue}<br/>${(point.value / 100).toFixed(2)} 元`
      },
      textStyle: BASE_TEXT,
      backgroundColor: '#ffffff',
      borderColor: '#000000',
  borderWidth: 3,
    },
    xAxis: {
      type: 'category',
      data: dates,
      boundaryGap: false,
      axisLine: { lineStyle: { color: '#000000', width: 2 } },
      axisLabel: { ...BASE_TEXT, hideOverlap: true },
    },
    yAxis: {
      type: 'value',
      splitLine: { lineStyle: { color: 'rgba(0,0,0,.14)' } },
      axisLabel: {
        ...BASE_TEXT,
        formatter: (value) => (value / 100).toFixed(0),
      },
    },
    series: [
      {
        type: 'line',
        smooth: false,
        symbolSize: 4,
        areaStyle: { color: 'rgba(0,191,255,.22)' },
        data: values,
      },
    ],
  }
}

export function natureBarOption({ data }) {
  return {
    color: CHART_COLORS,
    grid: { left: 8, right: 16, top: 8, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (params) => {
        const point = params[0]
        return `${point.name}<br/>${(point.value / 100).toFixed(2)} 元`
      },
      textStyle: BASE_TEXT,
      backgroundColor: '#ffffff',
      borderColor: '#000000',
  borderWidth: 3,
    },
    xAxis: { type: 'value', splitLine: { lineStyle: { color: 'rgba(0,0,0,.14)' } }, axisLabel: { ...BASE_TEXT } },
    yAxis: {
      type: 'category',
      data: data.map((item) => item.name),
      axisLine: { lineStyle: { color: '#000000', width: 2 } },
      axisLabel: BASE_TEXT,
    },
    series: [
      {
        type: 'bar',
        barMaxWidth: 16,
        itemStyle: { borderRadius: [0, 3, 3, 0] },
        data: data.map((item, index) => ({
          value: item.value,
          itemStyle: { color: CHART_COLORS[index % CHART_COLORS.length] },
        })),
      },
    ],
  }
}
