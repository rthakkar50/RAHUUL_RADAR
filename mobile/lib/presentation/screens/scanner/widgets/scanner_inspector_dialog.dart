import 'package:flutter/material.dart';
import '../../../../data/models/scan_result_model.dart';

class ScannerInspectorDialog extends StatelessWidget {
  final ScanResultModel item;

  const ScannerInspectorDialog({super.key, required this.item});

  static void show(BuildContext context, ScanResultModel item) {
    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (context) => ScannerInspectorDialog(item: item),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final isDark = theme.brightness == Brightness.dark;
    final bgColor = isDark ? const Color(0xFF1E222D) : Colors.white;
    final cardColor = isDark
        ? const Color(0xFF2A2E39)
        : const Color(0xFFF2F4F7);
    final sig = item.signal?.trim().toUpperCase() ?? '';
    final isBuy = sig.contains('BUY');
    final sigColor = isBuy
        ? Colors.green
        : (sig.contains('SELL') ? Colors.red : Colors.orange);

    final scores = item.scores;
    final indicators = item.indicators;

    return Container(
      height: MediaQuery.of(context).size.height * 0.85,
      decoration: BoxDecoration(
        color: bgColor,
        borderRadius: const BorderRadius.vertical(top: Radius.circular(20)),
      ),
      child: Column(
        children: [
          // Drag Handle
          const SizedBox(height: 12),
          Container(
            width: 40,
            height: 4,
            decoration: BoxDecoration(
              color: Colors.grey.withValues(alpha: 0.4),
              borderRadius: BorderRadius.circular(2),
            ),
          ),
          const SizedBox(height: 12),

          // Header
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 20),
            child: Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      item.symbol,
                      style: theme.textTheme.titleLarge?.copyWith(
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    Text(
                      '${item.company} • ${item.sector}',
                      style: theme.textTheme.bodySmall?.copyWith(
                        color: theme.textTheme.bodySmall?.color?.withValues(
                          alpha: 0.7,
                        ),
                      ),
                    ),
                  ],
                ),
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 12,
                    vertical: 6,
                  ),
                  decoration: BoxDecoration(
                    color: sigColor.withValues(alpha: 0.15),
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: sigColor.withValues(alpha: 0.5)),
                  ),
                  child: Text(
                    sig.isNotEmpty ? sig : '--',
                    style: TextStyle(
                      color: sigColor,
                      fontWeight: FontWeight.bold,
                      fontSize: 14,
                    ),
                  ),
                ),
              ],
            ),
          ),

          const Divider(height: 24),

          // Main Inspector Content
          Expanded(
            child: ListView(
              padding: const EdgeInsets.symmetric(horizontal: 20),
              children: [
                // Price & Target Grid
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: cardColor,
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Column(
                    children: [
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          _buildPriceBox(
                            'CMP',
                            item.price != null
                                ? '₹${item.price!.toStringAsFixed(2)}'
                                : '--',
                            theme,
                          ),
                          _buildPriceBox(
                            'Entry',
                            item.entry != null
                                ? '₹${item.entry!.toStringAsFixed(2)}'
                                : '--',
                            theme,
                          ),
                          _buildPriceBox(
                            'Stop Loss',
                            item.stopLoss != null
                                ? '₹${item.stopLoss!.toStringAsFixed(2)}'
                                : '--',
                            theme,
                            color: Colors.red,
                          ),
                          _buildPriceBox(
                            'Target 1',
                            item.target1 != null
                                ? '₹${item.target1!.toStringAsFixed(2)}'
                                : '--',
                            theme,
                            color: Colors.green,
                          ),
                        ],
                      ),
                    ],
                  ),
                ),

                const SizedBox(height: 16),

                // Decision Trace & Reasons
                _buildSectionHeader(
                  'DECISION TRACE & EXPLANATION',
                  Icons.analytics_outlined,
                  theme,
                ),
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: cardColor,
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          Text(
                            'AI Score: ${item.score != null ? "${item.score!.toStringAsFixed(1)}/100" : "--"}',
                            style: const TextStyle(fontWeight: FontWeight.bold),
                          ),
                          Text(
                            'Confidence: ${item.confidence != null ? "${item.confidence!.toStringAsFixed(1)}%" : "--"}',
                            style: TextStyle(
                              fontWeight: FontWeight.bold,
                              color: sigColor,
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      if (item.whySelected.isNotEmpty) ...[
                        const Text(
                          'Top Accept Reasons:',
                          style: TextStyle(
                            fontSize: 12,
                            fontWeight: FontWeight.bold,
                            color: Colors.grey,
                          ),
                        ),
                        const SizedBox(height: 4),
                        ...item.whySelected.map(
                          (r) => Padding(
                            padding: const EdgeInsets.only(bottom: 4),
                            child: Row(
                              children: [
                                const Icon(
                                  Icons.check_circle,
                                  size: 14,
                                  color: Colors.green,
                                ),
                                const SizedBox(width: 6),
                                Expanded(
                                  child: Text(
                                    r,
                                    style: const TextStyle(fontSize: 13),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ],
                      if (item.reasons.isNotEmpty) ...[
                        const SizedBox(height: 8),
                        const Text(
                          'Pipeline Decision Factors:',
                          style: TextStyle(
                            fontSize: 12,
                            fontWeight: FontWeight.bold,
                            color: Colors.grey,
                          ),
                        ),
                        const SizedBox(height: 4),
                        ...item.reasons.map(
                          (r) => Padding(
                            padding: const EdgeInsets.only(bottom: 4),
                            child: Row(
                              children: [
                                const Icon(
                                  Icons.info_outline,
                                  size: 14,
                                  color: Colors.blue,
                                ),
                                const SizedBox(width: 6),
                                Expanded(
                                  child: Text(
                                    r,
                                    style: const TextStyle(fontSize: 13),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ],
                  ),
                ),

                const SizedBox(height: 16),

                // Scores Breakdown
                _buildSectionHeader(
                  'QUANT SCORE BREAKDOWN',
                  Icons.speed,
                  theme,
                ),
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: cardColor,
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Column(
                    children: [
                      _buildScoreRow('Trend Score', scores['trend'], theme),
                      _buildScoreRow('Momentum Score', scores['momentum'], theme),
                      _buildScoreRow('Structure Score', scores['structure'], theme),
                      _buildScoreRow('Volume Score', scores['volume'], theme),
                      _buildScoreRow('Risk Score', scores['risk'], theme),
                    ],
                  ),
                ),

                const SizedBox(height: 16),

                // Technical Indicators Inspector
                _buildSectionHeader(
                  'TECHNICAL INDICATOR INSPECTOR',
                  Icons.bar_chart,
                  theme,
                ),
                const SizedBox(height: 8),
                Container(
                  padding: const EdgeInsets.all(14),
                  decoration: BoxDecoration(
                    color: cardColor,
                    borderRadius: BorderRadius.circular(12),
                  ),
                  child: Wrap(
                    spacing: 12,
                    runSpacing: 12,
                    children: [
                      _buildIndicatorChip(
                        'RSI (14)',
                        _formatNumber(indicators['rsi'], decimals: 1),
                      ),
                      _buildIndicatorChip(
                        'ADX (14)',
                        _formatNumber(indicators['adx'], decimals: 1),
                      ),
                      _buildIndicatorChip(
                        'EMA 20',
                        _formatCurrency(indicators['ema_20'], decimals: 1),
                      ),
                      _buildIndicatorChip(
                        'EMA 50',
                        _formatCurrency(indicators['ema_50'], decimals: 1),
                      ),
                      _buildIndicatorChip(
                        'VWAP',
                        _formatCurrency(indicators['vwap'], decimals: 1),
                      ),
                      _buildIndicatorChip(
                        'ATR (14)',
                        _formatCurrency(indicators['atr'], decimals: 2),
                      ),
                      _buildIndicatorChip('Volume', item.volume),
                      _buildIndicatorChip(
                        'Delivery',
                        _formatPercent(indicators['delivery_pct']),
                      ),
                      _buildIndicatorChip(
                        'Rel Strength',
                        _formatNumber(item.rsScore, decimals: 1),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 24),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildPriceBox(
    String label,
    String value,
    ThemeData theme, {
    Color? color,
  }) {
    return Column(
      children: [
        Text(label, style: const TextStyle(fontSize: 11, color: Colors.grey)),
        const SizedBox(height: 2),
        Text(
          value,
          style: TextStyle(
            fontSize: 13,
            fontWeight: FontWeight.bold,
            color: color ?? theme.textTheme.bodyLarge?.color,
          ),
        ),
      ],
    );
  }

  Widget _buildSectionHeader(String title, IconData icon, ThemeData theme) {
    return Row(
      children: [
        Icon(icon, size: 16, color: Colors.blue),
        const SizedBox(width: 6),
        Text(
          title,
          style: const TextStyle(
            fontSize: 12,
            fontWeight: FontWeight.bold,
            letterSpacing: 0.8,
            color: Colors.blue,
          ),
        ),
      ],
    );
  }

  String _formatNumber(dynamic raw, {int decimals = 1}) {
    if (raw is num && raw.isFinite) {
      return raw.toStringAsFixed(decimals);
    }
    return 'N/A';
  }

  String _formatCurrency(dynamic raw, {int decimals = 1}) {
    if (raw is num && raw.isFinite) {
      return '₹${raw.toStringAsFixed(decimals)}';
    }
    return 'N/A';
  }

  String _formatPercent(dynamic raw) {
    if (raw is num && raw.isFinite) {
      return '${raw.toStringAsFixed(0)}%';
    }
    return 'N/A';
  }

  Widget _buildScoreRow(String label, dynamic val, ThemeData theme) {
    final bool hasValue = val is num && val.isFinite;
    final double v = hasValue ? val.toDouble() : 0.0;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          SizedBox(
            width: 120,
            child: Text(label, style: const TextStyle(fontSize: 13)),
          ),
          Expanded(
            child: LinearProgressIndicator(
              value: hasValue ? (v / 100.0).clamp(0.0, 1.0) : 0.0,
              backgroundColor: Colors.grey.withValues(alpha: 0.2),
              color: !hasValue
                  ? Colors.grey
                  : (v >= 70
                      ? Colors.green
                      : (v >= 50 ? Colors.blue : Colors.orange)),
              minHeight: 6,
            ),
          ),
          const SizedBox(width: 12),
          Text(
            hasValue ? '${v.toStringAsFixed(0)}/100' : 'N/A',
            style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
          ),
        ],
      ),
    );
  }

  Widget _buildIndicatorChip(String label, String value) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: Colors.blue.withValues(alpha: 0.08),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: Colors.blue.withValues(alpha: 0.2)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(label, style: const TextStyle(fontSize: 10, color: Colors.grey)),
          Text(
            value,
            style: const TextStyle(fontSize: 12, fontWeight: FontWeight.bold),
          ),
        ],
      ),
    );
  }
}
