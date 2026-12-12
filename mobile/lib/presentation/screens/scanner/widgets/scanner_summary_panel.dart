import 'package:flutter/material.dart';
import '../../../../data/models/scan_response_model.dart';
import '../../../../data/models/scan_result_model.dart';

class ScannerSummaryPanel extends StatelessWidget {
  final ScanResponseModel response;
  final String universeName;

  const ScannerSummaryPanel({
    super.key,
    required this.response,
    required this.universeName,
  });

  static const Color _buyColor = Color(0xFF10B981);
  static const Color _sellColor = Color(0xFFEF4444);
  static const Color _watchColor = Color(0xFFD97706);

  static String _signalCategory(String? rawSignal) {
    final sig = rawSignal?.trim().toUpperCase() ?? '';
    switch (sig) {
      case 'BUY':
      case 'STRONG_BUY':
      case 'INSTITUTIONAL_BUY':
        return 'BUY';
      case 'SELL':
      case 'STRONG_SELL':
      case 'INSTITUTIONAL_SELL':
      case 'EARLY SELL':
        return 'SELL';
      case 'WATCH':
      case 'READY':
        return 'WATCH';
      default:
        return 'OTHER';
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final mutedText = colors.onSurface.withValues(alpha: 0.62);

    final resp = response;
    final eligible = resp.qualifiedResults.where((r) {
      final status = r.status?.trim().toUpperCase() ?? '';
      if (status == 'NO_DATA' || status == 'INSUFFICIENT_DATA') return false;
      return _signalCategory(r.signal) != 'OTHER';
    }).toList();

    final buyCount = eligible
        .where((r) => _signalCategory(r.signal) == 'BUY')
        .length;
    final sellCount = eligible
        .where((r) => _signalCategory(r.signal) == 'SELL')
        .length;
    final watchCount = eligible
        .where((r) => _signalCategory(r.signal) == 'WATCH')
        .length;

    final warnings = <String>[];
    if (resp.isStale) {
      warnings.add('Stale cache (${resp.formattedCacheAge})');
    }
    if (resp.fallbackUsed) {
      warnings.add('Fallback feed (${resp.provider})');
    }
    if (resp.provider.trim().toUpperCase().contains('PAYTM') &&
        !resp.paytmAuthenticated) {
      warnings.add('Paytm unauthenticated');
    }
    if (resp.marketStatus.trim().toUpperCase() == 'CLOSED') {
      warnings.add('Market closed');
    }
    if (resp.providerHealth.trim().toUpperCase() == 'DEGRADED') {
      warnings.add('Provider degraded');
    }

    return Container(
      margin: const EdgeInsets.fromLTRB(12, 4, 12, 2),
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
      decoration: BoxDecoration(
        color: colors.surface,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Flexible(
                child: Text(
                  '$universeName Summary',
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                    color: mutedText,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              _qualityBadge(resp.marketQuality),
            ],
          ),
          const SizedBox(height: 2),
          Row(
            children: [
              Expanded(
                child: _countCell(
                  context,
                  label: 'Qualified',
                  count: '${eligible.length}',
                  color: colors.onSurface,
                ),
              ),
              Expanded(
                child: _countCell(
                  context,
                  label: 'BUY',
                  count: '$buyCount',
                  color: _buyColor,
                ),
              ),
              Expanded(
                child: _countCell(
                  context,
                  label: 'SELL',
                  count: '$sellCount',
                  color: _sellColor,
                ),
              ),
              Expanded(
                child: _countCell(
                  context,
                  label: 'WATCH',
                  count: '$watchCount',
                  color: _watchColor,
                ),
              ),
            ],
          ),
          if (warnings.isNotEmpty) ...[
            const SizedBox(height: 2),
            Container(
              width: double.infinity,
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
              decoration: BoxDecoration(
                color: _watchColor.withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(5),
                border: Border.all(color: _watchColor.withValues(alpha: 0.35)),
              ),
              child: Text(
                warnings.join(' • '),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  fontSize: 10,
                  fontWeight: FontWeight.w500,
                  color: _watchColor,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _countCell(
    BuildContext context, {
    required String label,
    required String count,
    required Color color,
  }) {
    final muted = Theme.of(
      context,
    ).colorScheme.onSurface.withValues(alpha: 0.58);
    return Column(
      children: [
        Text(
          count,
          style: TextStyle(
            fontSize: 12,
            fontWeight: FontWeight.w700,
            color: color,
          ),
        ),
        Text(
          label,
          style: TextStyle(
            fontSize: 10,
            fontWeight: FontWeight.w500,
            color: muted,
          ),
        ),
      ],
    );
  }

  Widget _qualityBadge(String quality) {
    final q = quality.trim().toUpperCase();
    Color col = _buyColor;
    if (q == 'MEDIUM') col = _watchColor;
    if (q == 'LOW' || q == 'NO TRADE') col = _sellColor;

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: col.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(6),
        border: Border.all(color: col.withValues(alpha: 0.5)),
      ),
      child: Text(
        'QUALITY: $quality',
        style: TextStyle(fontSize: 10, fontWeight: FontWeight.w700, color: col),
      ),
    );
  }
}

class AdvancedDiagnosticsWidget extends StatefulWidget {
  final ScanResponseModel? response;

  const AdvancedDiagnosticsWidget({super.key, this.response});

  @override
  State<AdvancedDiagnosticsWidget> createState() =>
      _AdvancedDiagnosticsWidgetState();
}

class _AdvancedDiagnosticsWidgetState extends State<AdvancedDiagnosticsWidget> {
  bool _isExpanded = false;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final resp = widget.response;

    return Container(
      margin: const EdgeInsets.only(top: 12, bottom: 20),
      decoration: BoxDecoration(
        color: colors.surface,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Padding(
        padding: const EdgeInsets.all(10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            InkWell(
              onTap: () => setState(() => _isExpanded = !_isExpanded),
              borderRadius: BorderRadius.circular(8),
              child: Container(
                padding: const EdgeInsets.symmetric(
                  horizontal: 12,
                  vertical: 8,
                ),
                decoration: BoxDecoration(
                  color: colors.primary.withValues(alpha: 0.08),
                  borderRadius: BorderRadius.circular(8),
                  border: Border.all(
                    color: colors.primary.withValues(alpha: 0.25),
                  ),
                ),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    Icon(
                      _isExpanded
                          ? Icons.keyboard_arrow_up
                          : Icons.keyboard_arrow_down,
                      color: colors.primary,
                      size: 16,
                    ),
                    const SizedBox(width: 6),
                    Text(
                      _isExpanded
                          ? 'Hide Diagnostics'
                          : 'Show Diagnostics',
                      style: TextStyle(
                        fontSize: 11,
                        fontWeight: FontWeight.w600,
                        color: colors.primary,
                      ),
                    ),
                  ],
                ),
              ),
            ),
            if (_isExpanded && resp != null) ...[
              const SizedBox(height: 10),
              Wrap(
                spacing: 12,
                runSpacing: 6,
                children: [
                  _telemetryItem(
                    context,
                    Icons.satellite_alt_outlined,
                    'Provider: ${resp.provider}',
                  ),
                  _telemetryItem(
                    context,
                    Icons.speed_outlined,
                    'Latency: ${resp.providerLatency}',
                  ),
                  _telemetryItem(
                    context,
                    Icons.history_toggle_off,
                    'Cache Age: ${resp.formattedCacheAge}',
                  ),
                  _telemetryItem(
                    context,
                    Icons.verified_user_outlined,
                    'Health: ${resp.providerHealth} | Mkt: ${resp.marketStatus}',
                  ),
                ],
              ),
              const SizedBox(height: 10),
              _buildExplainabilitySection(context, resp),
              const SizedBox(height: 10),
              _buildTodaysBestSection(context, resp.qualifiedResults),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildExplainabilitySection(
    BuildContext context,
    ScanResponseModel resp,
  ) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final muted = colors.onSurface.withValues(alpha: 0.65);
    final rejections = resp.rejectionAnalytics;

    return Container(
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: colors.onSurface.withValues(alpha: 0.03),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            'REJECTION BREAKDOWN',
            style: TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w700,
              color: muted,
              letterSpacing: 0.5,
            ),
          ),
          const SizedBox(height: 6),
          if (rejections.isEmpty)
            Text(
              'No rejection telemetry available.',
              style: TextStyle(fontSize: 11, color: muted),
            )
          else
            Wrap(
              spacing: 8,
              runSpacing: 4,
              children: rejections.entries.map((e) {
                return Text(
                  '${e.key}: ${e.value}',
                  style: TextStyle(fontSize: 11, color: colors.onSurface),
                );
              }).toList(),
            ),
        ],
      ),
    );
  }

  Widget _buildTodaysBestSection(
    BuildContext context,
    List<ScanResultModel> qualified,
  ) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final muted = colors.onSurface.withValues(alpha: 0.65);

    final top10 = qualified
        .where((r) {
          final status = r.status?.trim().toUpperCase() ?? '';
          if (status == 'NO_DATA' || status == 'INSUFFICIENT_DATA') {
            return false;
          }
          return ScannerSummaryPanel._signalCategory(r.signal) != 'OTHER';
        })
        .take(10)
        .toList();

    return Container(
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: colors.onSurface.withValues(alpha: 0.03),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            "TODAY'S TOP 10 SIGNALS (ALL)",
            style: TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w700,
              color: muted,
              letterSpacing: 0.5,
            ),
          ),
          const SizedBox(height: 8),
          if (top10.isEmpty)
            Text(
              'No qualified signals currently available.',
              style: TextStyle(fontSize: 11, color: muted),
            )
          else
            Column(
              children: List.generate(top10.length, (idx) {
                final item = top10[idx];
                final cat = ScannerSummaryPanel._signalCategory(item.signal);
                final Color badgeColor = cat == 'BUY'
                    ? ScannerSummaryPanel._buyColor
                    : cat == 'SELL'
                        ? ScannerSummaryPanel._sellColor
                        : ScannerSummaryPanel._watchColor;
                return Padding(
                  padding: const EdgeInsets.symmetric(vertical: 3),
                  child: Row(
                    children: [
                      SizedBox(
                        width: 24,
                        child: Text(
                          '#${idx + 1}',
                          style: TextStyle(
                            fontSize: 10,
                            fontWeight: FontWeight.w700,
                            color: muted,
                          ),
                        ),
                      ),
                      Expanded(
                        child: Text(
                          item.symbol,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            fontSize: 11,
                            fontWeight: FontWeight.w600,
                            color: colors.onSurface,
                          ),
                        ),
                      ),
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 6,
                          vertical: 2,
                        ),
                        decoration: BoxDecoration(
                          color: badgeColor.withValues(alpha: 0.14),
                          borderRadius: BorderRadius.circular(4),
                        ),
                        child: Text(
                          item.displaySignal,
                          style: TextStyle(
                            fontSize: 9,
                            fontWeight: FontWeight.bold,
                            color: badgeColor,
                          ),
                        ),
                      ),
                    ],
                  ),
                );
              }),
            ),
        ],
      ),
    );
  }

  Widget _telemetryItem(BuildContext context, IconData icon, String text) {
    final colors = Theme.of(context).colorScheme;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Icon(icon, size: 12, color: colors.primary),
        const SizedBox(width: 4),
        Text(
          text,
          style: TextStyle(
            fontSize: 10,
            color: colors.onSurface.withValues(alpha: 0.72),
          ),
        ),
      ],
    );
  }
}
