import 'package:flutter/material.dart';
import '../../data/models/scan_result_model.dart';
import '../screens/scanner/widgets/scanner_inspector_dialog.dart';
import 'order_preview_modal.dart';

class UnifiedScannerCard extends StatelessWidget {
  final ScanResultModel item;
  final int rank;
  final String scannerType;
  final bool isHeld;
  final bool isPending;
  final bool isStale;
  final bool fallbackUsed;
  final String marketStatus;
  final VoidCallback onTap;
  final void Function(ScanResultModel)? onCompareSelect;

  const UnifiedScannerCard({
    super.key,
    required this.item,
    required this.rank,
    this.scannerType = 'Swing',
    this.isHeld = false,
    this.isPending = false,
    this.isStale = false,
    this.fallbackUsed = false,
    this.marketStatus = 'UNKNOWN',
    required this.onTap,
    this.onCompareSelect,
  });

  static const Color _buyColor = Color(0xFF10B981);
  static const Color _sellColor = Color(0xFFEF4444);
  static const Color _watchColor = Color(0xFFD97706);

  String get _normalizedSignal => item.signal?.trim().toUpperCase() ?? '';

  Color get sigColor {
    switch (_normalizedSignal) {
      case 'BUY':
      case 'STRONG_BUY':
      case 'INSTITUTIONAL_BUY':
        return _buyColor;
      case 'SELL':
      case 'STRONG_SELL':
      case 'INSTITUTIONAL_SELL':
      case 'EARLY SELL':
        return _sellColor;
      case 'WATCH':
      case 'READY':
      default:
        return _watchColor;
    }
  }

  String _fmtCurrency(double? val) {
    if (val == null || !val.isFinite) return '--';
    return '₹${val.toStringAsFixed(2)}';
  }

  String _fmtValueOrDash(String raw) {
    final cleaned = raw.trim();
    if (cleaned.isEmpty ||
        cleaned.toUpperCase() == 'N/A' ||
        cleaned.toUpperCase() == 'UNKNOWN' ||
        cleaned == '-') {
      return '--';
    }
    return cleaned;
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final mutedText = colors.onSurface.withValues(alpha: 0.62);

    final String sigLabel = _normalizedSignal.isNotEmpty
        ? _normalizedSignal
        : '--';
    final String badgeText = isStale ? '$sigLabel (CACHED)' : sigLabel;
    final Color badgeColor = isStale ? _watchColor : sigColor;

    final String scoreStr = (item.score != null && item.score!.isFinite)
        ? item.score!.toStringAsFixed(1)
        : '--';
    final String confStr =
        (item.confidence != null && item.confidence!.isFinite)
        ? '${item.confidence!.toStringAsFixed(0)}%'
        : '--';

    final String sectorText = _fmtValueOrDash(item.sector);
    final String riskText = _fmtValueOrDash(item.riskGrade);
    final String rrText = _fmtValueOrDash(item.riskReward);
    final String tsText = _fmtValueOrDash(item.timestamp);

    final String statusOrTimestamp;
    final Color statusColor;
    if (isStale) {
      statusOrTimestamp = 'CACHED SNAPSHOT • Verify Live Price';
      statusColor = _watchColor;
    } else if (fallbackUsed) {
      statusOrTimestamp = 'Fallback Feed • Verify Broker LTP';
      statusColor = _watchColor;
    } else if (marketStatus.toUpperCase() == 'CLOSED') {
      statusOrTimestamp = 'Market Closed • $tsText';
      statusColor = mutedText;
    } else {
      statusOrTimestamp = tsText;
      statusColor = mutedText;
    }

    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      decoration: BoxDecoration(
        color: colors.surface,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: theme.dividerColor, width: 1),
      ),
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          borderRadius: BorderRadius.circular(12),
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(14, 12, 10, 12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                // Header: Rank, Symbol, Company/Sector, Signal Badge, Overflow Menu
                Row(
                  crossAxisAlignment: CrossAxisAlignment.center,
                  children: [
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 7,
                        vertical: 3,
                      ),
                      decoration: BoxDecoration(
                        color: colors.onSurface.withValues(alpha: 0.06),
                        borderRadius: BorderRadius.circular(6),
                      ),
                      child: Text(
                        '#$rank',
                        style: TextStyle(
                          color: mutedText,
                          fontSize: 11,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              Flexible(
                                child: Text(
                                  item.symbol,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    color: colors.onSurface,
                                    fontWeight: FontWeight.w700,
                                    fontSize: 15,
                                  ),
                                ),
                              ),
                              if (isHeld) ...[
                                const SizedBox(width: 6),
                                _subtleTag(context, 'Holding', colors.primary),
                              ] else if (isPending) ...[
                                const SizedBox(width: 6),
                                _subtleTag(context, 'Pending', _watchColor),
                              ],
                            ],
                          ),
                          const SizedBox(height: 2),
                          Text(
                            sectorText,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(color: mutedText, fontSize: 11),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(width: 6),
                    _signalBadge(badgeText, badgeColor),
                    PopupMenuButton<String>(
                      icon: Icon(Icons.more_vert, size: 18, color: mutedText),
                      padding: EdgeInsets.zero,
                      constraints: const BoxConstraints(
                        minWidth: 28,
                        minHeight: 28,
                      ),
                      onSelected: (action) {
                        if (action == 'inspect') {
                          ScannerInspectorDialog.show(context, item);
                        } else if (action == 'compare' &&
                            onCompareSelect != null) {
                          onCompareSelect!(item);
                        } else if (action == 'paper_trade') {
                          OrderPreviewModal.show(context, item);
                        }
                      },
                      itemBuilder: (ctx) => [
                        const PopupMenuItem(
                          value: 'inspect',
                          child: Text('Inspect'),
                        ),
                        if (onCompareSelect != null)
                          const PopupMenuItem(
                            value: 'compare',
                            child: Text('Compare'),
                          ),
                        const PopupMenuItem(
                          value: 'paper_trade',
                          child: Text('Paper Trade'),
                        ),
                      ],
                    ),
                  ],
                ),

                const SizedBox(height: 10),
                Divider(height: 1, color: theme.dividerColor),
                const SizedBox(height: 10),

                // Main metrics: Price | AI Score | Confidence
                Row(
                  children: [
                    Expanded(
                      child: _metricCell(
                        context,
                        label: 'Price',
                        value: _fmtCurrency(item.price),
                      ),
                    ),
                    Expanded(
                      child: _metricCell(
                        context,
                        label: 'AI Score',
                        value: scoreStr,
                        valueColor: sigColor,
                      ),
                    ),
                    Expanded(
                      child: _metricCell(
                        context,
                        label: 'Confidence',
                        value: confStr,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),

                // Trade levels: Entry | Stop Loss | Target 1
                Row(
                  children: [
                    Expanded(
                      child: _metricCell(
                        context,
                        label: 'Entry',
                        value: _fmtCurrency(item.entry),
                      ),
                    ),
                    Expanded(
                      child: _metricCell(
                        context,
                        label: 'Stop Loss',
                        value: _fmtCurrency(item.stopLoss),
                      ),
                    ),
                    Expanded(
                      child: _metricCell(
                        context,
                        label: 'Target 1',
                        value: _fmtCurrency(item.target1),
                      ),
                    ),
                  ],
                ),

                const SizedBox(height: 10),
                Divider(height: 1, color: theme.dividerColor),
                const SizedBox(height: 8),

                // Footer: Risk Grade, R:R, Timestamp / Stale / Fallback warning
                Row(
                  children: [
                    Text(
                      'Risk: $riskText  •  R:R $rrText',
                      style: TextStyle(
                        color: mutedText,
                        fontSize: 11,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        statusOrTimestamp,
                        textAlign: TextAlign.right,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: statusColor,
                          fontSize: 11,
                          fontWeight: (isStale || fallbackUsed)
                              ? FontWeight.w600
                              : FontWeight.w400,
                        ),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _metricCell(
    BuildContext context, {
    required String label,
    required String value,
    Color? valueColor,
  }) {
    final colors = Theme.of(context).colorScheme;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: TextStyle(
            color: colors.onSurface.withValues(alpha: 0.55),
            fontSize: 10,
          ),
        ),
        const SizedBox(height: 2),
        Text(
          value,
          overflow: TextOverflow.ellipsis,
          style: TextStyle(
            color: valueColor ?? colors.onSurface,
            fontSize: 13,
            fontWeight: FontWeight.w600,
          ),
        ),
      ],
    );
  }

  Widget _signalBadge(String text, Color color) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(6),
        border: Border.all(color: color.withValues(alpha: 0.5)),
      ),
      child: Text(
        text,
        style: TextStyle(
          color: color,
          fontSize: 11,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }

  Widget _subtleTag(BuildContext context, String text, Color color) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(4),
      ),
      child: Text(
        text,
        style: TextStyle(
          color: color,
          fontSize: 10,
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }
}
