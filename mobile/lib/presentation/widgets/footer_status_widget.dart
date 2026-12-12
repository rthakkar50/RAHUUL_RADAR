import 'package:flutter/material.dart';
import '../../core/network/network_manager.dart';

class FooterStatusWidget extends StatelessWidget {
  final String? provider;
  final String? providerHealth;
  final bool? fallbackUsed;
  final String? marketStatus;

  const FooterStatusWidget({
    super.key,
    this.provider,
    this.providerHealth,
    this.fallbackUsed,
    this.marketStatus,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final nm = NetworkManager.instance;
    final isOnline =
        nm.state != NetworkState.offline && nm.state != NetworkState.error;
    final resolvedProvider = (provider != null && provider!.trim().isNotEmpty)
        ? provider!.trim()
        : nm.provider;
    final resolvedHealth =
        (providerHealth != null && providerHealth!.trim().isNotEmpty)
        ? providerHealth!.trim().toUpperCase()
        : nm.providerHealth.toUpperCase();
    final resolvedFallback = fallbackUsed ?? nm.fallbackUsed;
    final resolvedMarket =
        (marketStatus != null && marketStatus!.trim().isNotEmpty)
        ? marketStatus!.trim()
        : nm.marketStatus;

    Color statusColor;
    if (!isOnline) {
      statusColor = const Color(0xFFEF4444);
    } else if (resolvedFallback ||
        resolvedHealth == 'DEGRADED' ||
        !nm.paytmAuthenticated) {
      statusColor = const Color(0xFFD97706);
    } else if (resolvedHealth == 'HEALTHY') {
      statusColor = const Color(0xFF10B981);
    } else {
      statusColor = colors.onSurface.withValues(alpha: 0.45);
    }

    String providerDisplay = resolvedProvider;
    if (resolvedFallback &&
        !providerDisplay.toLowerCase().contains('fallback')) {
      providerDisplay = '$providerDisplay (Fallback)';
    }
    if (resolvedHealth.isNotEmpty && resolvedHealth != 'UNKNOWN') {
      providerDisplay = '$providerDisplay [$resolvedHealth]';
    }

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      decoration: BoxDecoration(
        color: theme.scaffoldBackgroundColor,
        border: Border(
          top: BorderSide(color: theme.dividerColor, width: 1),
        ),
      ),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Flexible(
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Container(
                  width: 8,
                  height: 8,
                  decoration: BoxDecoration(
                    color: statusColor,
                    shape: BoxShape.circle,
                  ),
                ),
                const SizedBox(width: 6),
                Flexible(
                  child: Text(
                    'Provider: $providerDisplay',
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: colors.onSurface.withValues(alpha: 0.65),
                      fontSize: 10,
                    ),
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          Flexible(
            child: Text(
              'Market: $resolvedMarket • Latency: ${nm.latencyMs}ms • v${nm.serverVersion}',
              overflow: TextOverflow.ellipsis,
              textAlign: TextAlign.right,
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.80),
                fontSize: 10,
              ),
            ),
          ),
        ],
      ),
    );
  }
}
