import 'package:flutter/material.dart';
import '../../../data/models/portfolio_model.dart';
import '../../../data/repositories/paper_trading_repository.dart';

enum PositionSource { paper, live, unknown }

abstract class PaperPositionActions {
  Future<PositionModel> exitPosition(PositionModel position);
  Future<PositionModel>? exitHalfPosition(PositionModel position, int exitQty) =>
      null;
  Future<PositionModel>? modifyStopLoss(PositionModel position, double newSl) =>
      null;
  Future<PositionModel>? modifyTarget(
    PositionModel position,
    double newTarget,
  ) =>
      null;
}

class PositionDetailScreen extends StatefulWidget {
  final PositionModel position;
  final PositionSource source;
  final PaperPositionActions? paperActions;

  const PositionDetailScreen({
    super.key,
    required this.position,
    this.source = PositionSource.unknown,
    this.paperActions,
  });

  @override
  State<PositionDetailScreen> createState() => _PositionDetailScreenState();
}

class _PositionDetailScreenState extends State<PositionDetailScreen> {
  late PositionModel _position = widget.position;
  bool _isSubmitting = false;
  String? _actionError;
  String? _actionSuccess;

  bool get _isVerifiedPaper => widget.source == PositionSource.paper;
  bool get _isOpen => _position.status.trim().toUpperCase() == 'OPEN';
  bool get _hasValidId => _position.id.trim().isNotEmpty;
  bool get _hasValidExitPrice => _position.cmp.isFinite && _position.cmp > 0;
  bool get _canRunPaperActions =>
      _isVerifiedPaper &&
      widget.paperActions != null &&
      _isOpen &&
      _hasValidId &&
      !_isSubmitting;

  String get _sourceBadgeLabel {
    switch (widget.source) {
      case PositionSource.paper:
        return 'PAPER POSITION';
      case PositionSource.live:
        return 'LIVE POSITION';
      case PositionSource.unknown:
        return 'UNKNOWN / UNVERIFIED POSITION';
    }
  }

  String get _disabledReason {
    if (widget.source == PositionSource.live) {
      return 'Live position operations are blocked in Paper Position Detail.';
    }
    if (widget.source == PositionSource.unknown) {
      return 'Position source is unverified. Paper actions are disabled.';
    }
    if (!_isOpen) {
      return 'Position is already closed (${_position.status}).';
    }
    if (!_hasValidId) {
      return 'Missing verified paper position ID.';
    }
    if (widget.paperActions == null) {
      return 'No verified paper-position mutation endpoint is connected for this view.';
    }
    if (!_hasValidExitPrice) {
      return 'Current market price (CMP) is unavailable; Exit is disabled.';
    }
    return 'Paper actions execute against Paper Trading backend only.';
  }

  Color _dirColor(bool isDark) =>
      _position.direction.toUpperCase() == 'BUY'
          ? (isDark ? Colors.greenAccent : Colors.green.shade700)
          : (isDark ? Colors.redAccent : Colors.red.shade700);

  Color _pnlColor(double pnl, bool isDark) => pnl > 0
      ? (isDark ? Colors.greenAccent : Colors.green.shade700)
      : pnl < 0
      ? (isDark ? Colors.redAccent : Colors.red.shade700)
      : Colors.grey;

  Future<void> _runPaperMutation(
    Future<PositionModel> Function() operation,
    String successMessage,
  ) async {
    if (_isSubmitting || !_isVerifiedPaper || !_isOpen) return;
    setState(() {
      _isSubmitting = true;
      _actionError = null;
      _actionSuccess = null;
    });

    try {
      final updated = await operation();
      if (!mounted) return;
      setState(() {
        _position = updated;
        _isSubmitting = false;
        _actionSuccess = successMessage;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _isSubmitting = false;
        _actionError = e.toString().replaceFirst('Exception: ', '');
      });
    }
  }

  Future<void> _confirmExit() async {
    final actions = widget.paperActions;
    if (!_canRunPaperActions || actions == null) return;

    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Confirm Paper Exit'),
        content: Text(
          'Close full PAPER position ${_position.symbol} (${_position.qty} shares)?',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Confirm Exit'),
          ),
        ],
      ),
    );

    if (confirmed != true || !mounted) return;
    await _runPaperMutation(
      () => actions.exitPosition(_position),
      'Paper position ${_position.symbol} closed.',
    );
  }

  Future<void> _confirmExitHalf(PaperPositionCapability actions) async {
    if (!_canRunPaperActions || _position.qty < 2) return;
    final exitQty = _position.qty ~/ 2;
    final remainingQty = _position.qty - exitQty;
    if (exitQty <= 0 || remainingQty <= 0) return;

    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Confirm Paper Exit Half'),
        content: Text(
          'Close $exitQty shares of PAPER ${_position.symbol}? Remaining quantity will be $remainingQty.',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('Confirm Exit Half'),
          ),
        ],
      ),
    );

    if (confirmed != true || !mounted) return;
    await _runPaperMutation(
      () => actions.exitHalfPosition(_position, exitQty),
      'Closed $exitQty shares of ${_position.symbol}.',
    );
  }

  Future<void> _promptModifyLevel(
    PaperPositionCapability actions, {
    required bool isStopLoss,
  }) async {
    if (!_canRunPaperActions) return;
    final currentVal = isStopLoss ? _position.sl : _position.target;
    final controller = TextEditingController(
      text: currentVal > 0 ? currentVal.toStringAsFixed(2) : '',
    );
    String? validationError;

    final proposed = await showDialog<double>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDialogState) => AlertDialog(
          title: Text(isStopLoss ? 'Modify Paper SL' : 'Modify Paper Target'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              TextField(
                controller: controller,
                keyboardType: const TextInputType.numberWithOptions(
                  decimal: true,
                ),
                decoration: InputDecoration(
                  labelText: isStopLoss ? 'New Stop Loss (₹)' : 'New Target (₹)',
                  errorText: validationError,
                ),
              ),
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: const Text('Cancel'),
            ),
            FilledButton(
              onPressed: () {
                final parsed = double.tryParse(controller.text.trim());
                if (parsed == null || !parsed.isFinite || parsed <= 0) {
                  setDialogState(() {
                    validationError = 'Enter a valid positive price.';
                  });
                  return;
                }
                final isBuy = _position.direction.toUpperCase() == 'BUY';
                if (isStopLoss) {
                  if (_position.cmp > 0 &&
                      ((isBuy && parsed >= _position.cmp) ||
                          (!isBuy && parsed <= _position.cmp))) {
                    setDialogState(() {
                      validationError = isBuy
                          ? 'BUY Stop Loss must be below CMP.'
                          : 'SELL Stop Loss must be above CMP.';
                    });
                    return;
                  }
                } else {
                  if (_position.cmp > 0 &&
                      ((isBuy && parsed <= _position.cmp) ||
                          (!isBuy && parsed >= _position.cmp))) {
                    setDialogState(() {
                      validationError = isBuy
                          ? 'BUY Target must be above CMP.'
                          : 'SELL Target must be below CMP.';
                    });
                    return;
                  }
                }
                Navigator.pop(ctx, parsed);
              },
              child: const Text('Save'),
            ),
          ],
        ),
      ),
    );

    if (proposed == null || !mounted) return;
    if (isStopLoss) {
      await _runPaperMutation(
        () => actions.modifyStopLoss(_position, proposed),
        'Stop Loss updated to ₹${proposed.toStringAsFixed(2)}.',
      );
    } else {
      await _runPaperMutation(
        () => actions.modifyTarget(_position, proposed),
        'Target updated to ₹${proposed.toStringAsFixed(2)}.',
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final dirColor = _dirColor(isDark);

    final pnl = _position.unrealizedPnl;
    final entry = _position.entryPrice;
    final cmp = _position.cmp;
    final sl = _position.sl;
    final target = _position.target;
    final risk = (entry - sl).abs();
    final reward = (target - entry).abs();

    String positionAge = 'N/A';
    try {
      if (_position.entryTime.isNotEmpty) {
        final entered = DateTime.parse(_position.entryTime.split('.').first);
        final diff = DateTime.now().difference(entered);
        if (diff.inDays > 0) {
          positionAge = '${diff.inDays}d ${diff.inHours % 24}h';
        } else if (diff.inHours > 0) {
          positionAge = '${diff.inHours}h ${diff.inMinutes % 60}m';
        } else {
          positionAge = '${diff.inMinutes}m';
        }
      }
    } catch (_) {}

    final cap = widget.paperActions is PaperPositionCapability
        ? widget.paperActions as PaperPositionCapability
        : null;
    final exitEnabled = _canRunPaperActions && _hasValidExitPrice;
    final exitHalfEnabled =
        _canRunPaperActions &&
        _hasValidExitPrice &&
        (cap?.supportsExitHalf ?? false) &&
        _position.qty >= 2;
    final modifySlEnabled =
        _canRunPaperActions && (cap?.supportsModifySl ?? false);
    final modifyTargetEnabled =
        _canRunPaperActions && (cap?.supportsModifyTarget ?? false);

    return Scaffold(
      appBar: AppBar(
        title: Text('${_position.symbol} Position'),
        actions: [
          Container(
            margin: const EdgeInsets.only(right: 16),
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(
              color: dirColor.withValues(alpha: 0.16),
              borderRadius: BorderRadius.circular(6),
              border: Border.all(color: dirColor),
            ),
            child: Text(
              _position.direction,
              style: TextStyle(
                color: dirColor,
                fontWeight: FontWeight.bold,
                fontSize: 13,
              ),
            ),
          ),
        ],
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Container(
              width: double.infinity,
              margin: const EdgeInsets.only(bottom: 12),
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              decoration: BoxDecoration(
                color: (_isVerifiedPaper ? Colors.amber : colors.error)
                    .withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(10),
                border: Border.all(
                  color: (_isVerifiedPaper ? Colors.amber : colors.error)
                      .withValues(alpha: 0.45),
                ),
              ),
              child: Text(
                '$_sourceBadgeLabel • Status: ${_position.status}',
                style: TextStyle(
                  color: colors.onSurface,
                  fontSize: 12,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ),
            _sectionCard(
              context,
              title: 'Position Overview',
              icon: Icons.account_balance_wallet,
              iconColor: colors.primary,
              children: [
                _detailRow(colors, 'Symbol', _position.symbol, colors.onSurface),
                _detailRow(
                  colors,
                  'Exchange',
                  '${_position.exchange} • ${_position.direction}',
                  dirColor,
                ),
                _detailRow(
                  colors,
                  'Quantity',
                  '${_position.qty} shares',
                  colors.onSurface,
                ),
                _detailRow(
                  colors,
                  'Position Age',
                  positionAge,
                  isDark ? Colors.cyanAccent : colors.primary,
                ),
                _detailRow(
                  colors,
                  'Entry Time',
                  _position.entryTime.isNotEmpty ? _position.entryTime : 'N/A',
                  colors.onSurface.withValues(alpha: 0.7),
                ),
              ],
            ),
            const SizedBox(height: 16),
            _sectionCard(
              context,
              title: 'Price Levels',
              icon: Icons.price_change,
              iconColor: isDark ? Colors.amberAccent : Colors.orange.shade800,
              children: [
                _detailRow(
                  colors,
                  'Entry Price',
                  '₹${entry.toStringAsFixed(2)}',
                  colors.primary,
                ),
                _detailRow(
                  colors,
                  'Current Price (CMP)',
                  '₹${cmp.toStringAsFixed(2)}',
                  cmp > entry
                      ? (isDark ? Colors.greenAccent : Colors.green.shade700)
                      : (isDark ? Colors.redAccent : Colors.red.shade700),
                ),
                _detailRow(
                  colors,
                  'Stop Loss',
                  '₹${sl.toStringAsFixed(2)}',
                  isDark ? Colors.redAccent : Colors.red.shade700,
                ),
                _detailRow(
                  colors,
                  'Target',
                  '₹${target.toStringAsFixed(2)}',
                  isDark ? Colors.greenAccent : Colors.green.shade700,
                ),
              ],
            ),
            const SizedBox(height: 16),
            _sectionCard(
              context,
              title: 'P&L & Risk',
              icon: Icons.analytics,
              iconColor: isDark ? Colors.purpleAccent : Colors.purple.shade700,
              children: [
                _detailRow(
                  colors,
                  'Unrealized P&L',
                  '₹${pnl.toStringAsFixed(2)} (${_position.pnlPct.toStringAsFixed(2)}%)',
                  _pnlColor(pnl, isDark),
                ),
                _detailRow(
                  colors,
                  'Margin Used',
                  '₹${_position.usedMargin.toStringAsFixed(2)}',
                  colors.onSurface,
                ),
                _detailRow(
                  colors,
                  'Risk (per share)',
                  '₹${risk.toStringAsFixed(2)}',
                  isDark ? Colors.redAccent : Colors.red.shade700,
                ),
                _detailRow(
                  colors,
                  'Reward (per share)',
                  '₹${reward.toStringAsFixed(2)}',
                  isDark ? Colors.greenAccent : Colors.green.shade700,
                ),
                _detailRow(
                  colors,
                  'Risk : Reward',
                  _position.riskReward,
                  isDark ? Colors.amberAccent : Colors.orange.shade800,
                ),
              ],
            ),
            const SizedBox(height: 16),
            _sectionCard(
              context,
              title: 'Quick Actions (Paper Only)',
              icon: Icons.bolt,
              iconColor: Colors.orangeAccent,
              children: [
                if (_isSubmitting) ...[
                  const LinearProgressIndicator(),
                  const SizedBox(height: 8),
                ],
                if (_actionError != null) ...[
                  Text(
                    _actionError!,
                    style: TextStyle(color: colors.error, fontSize: 12),
                  ),
                  const SizedBox(height: 8),
                ],
                if (_actionSuccess != null) ...[
                  Text(
                    _actionSuccess!,
                    style: TextStyle(
                      color: isDark ? Colors.greenAccent : Colors.green.shade700,
                      fontSize: 12,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                  const SizedBox(height: 8),
                ],
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: exitEnabled ? _confirmExit : null,
                        icon: const Icon(Icons.exit_to_app, size: 16),
                        label: const Text('Exit', style: TextStyle(fontSize: 12)),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: exitHalfEnabled && cap != null
                            ? () => _confirmExitHalf(cap)
                            : null,
                        icon: const Icon(Icons.call_split, size: 16),
                        label: const Text(
                          'Exit Half',
                          style: TextStyle(fontSize: 12),
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: modifySlEnabled && cap != null
                            ? () => _promptModifyLevel(cap, isStopLoss: true)
                            : null,
                        icon: const Icon(Icons.edit, size: 16),
                        label: const Text(
                          'Modify SL',
                          style: TextStyle(fontSize: 12),
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: modifyTargetEnabled && cap != null
                            ? () => _promptModifyLevel(cap, isStopLoss: false)
                            : null,
                        icon: const Icon(Icons.flag, size: 16),
                        label: const Text(
                          'Modify Target',
                          style: TextStyle(fontSize: 12),
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Text(
                  _disabledReason,
                  style: TextStyle(
                    fontSize: 11,
                    color: colors.onSurface.withValues(alpha: 0.65),
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _sectionCard(
    BuildContext context, {
    required String title,
    required IconData icon,
    required Color iconColor,
    required List<Widget> children,
  }) {
    final theme = Theme.of(context);
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: theme.cardColor,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: theme.dividerColor),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(icon, color: iconColor, size: 18),
              const SizedBox(width: 8),
              Text(
                title,
                style: TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.bold,
                  color: theme.colorScheme.onSurface,
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Divider(height: 1, color: theme.dividerColor),
          const SizedBox(height: 10),
          ...children,
        ],
      ),
    );
  }

  Widget _detailRow(
    ColorScheme colors,
    String label,
    String value,
    Color valueColor,
  ) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 5),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(
            label,
            style: TextStyle(
              color: colors.onSurface.withValues(alpha: 0.65),
              fontSize: 13,
            ),
          ),
          Text(
            value,
            style: TextStyle(
              color: valueColor,
              fontWeight: FontWeight.bold,
              fontSize: 13,
            ),
          ),
        ],
      ),
    );
  }
}

abstract class PaperPositionCapability extends PaperPositionActions {
  bool get supportsExitHalf => false;
  bool get supportsModifySl => false;
  bool get supportsModifyTarget => false;

  @override
  Future<PositionModel> exitHalfPosition(
    PositionModel position,
    int exitQty,
  );

  @override
  Future<PositionModel> modifyStopLoss(PositionModel position, double newSl);

  @override
  Future<PositionModel> modifyTarget(
    PositionModel position,
    double newTarget,
  );
}

class BackendPaperPositionActions extends PaperPositionCapability {
  final PaperTradingRepository repository;
  final Future<void> Function()? onMutated;

  BackendPaperPositionActions({
    required this.repository,
    this.onMutated,
  });

  @override
  bool get supportsExitHalf => true;

  @override
  bool get supportsModifySl => true;

  @override
  bool get supportsModifyTarget => true;

  @override
  Future<PositionModel> exitPosition(PositionModel position) async {
    if (!position.cmp.isFinite || position.cmp <= 0) {
      throw ArgumentError('Valid current market price (CMP) is required to exit.');
    }
    final res = await repository.closePosition(
      position.id,
      exitPrice: position.cmp,
      reason: 'MANUAL_EXIT',
    );
    await onMutated?.call();
    return position.copyWith(
      qty: (res['remaining_qty'] as num?)?.toInt() ?? 0,
      status: res['status']?.toString() ?? 'CLOSED',
    );
  }

  @override
  Future<PositionModel> exitHalfPosition(
    PositionModel position,
    int exitQty,
  ) async {
    if (!position.cmp.isFinite || position.cmp <= 0) {
      throw ArgumentError('Valid current market price (CMP) is required to exit.');
    }
    if (exitQty <= 0 || exitQty >= position.qty) {
      throw ArgumentError('Invalid partial exit quantity.');
    }
    final res = await repository.closePosition(
      position.id,
      exitPrice: position.cmp,
      reason: 'PARTIAL_EXIT',
      closeQty: exitQty,
    );
    await onMutated?.call();
    return position.copyWith(
      qty: (res['remaining_qty'] as num?)?.toInt() ?? (position.qty - exitQty),
      status: res['status']?.toString() ?? 'OPEN',
    );
  }

  @override
  Future<PositionModel> modifyStopLoss(
    PositionModel position,
    double newSl,
  ) async {
    final res = await repository.modifyPositionLevels(position.id, sl: newSl);
    await onMutated?.call();
    return position.copyWith(
      sl: (res['sl'] as num?)?.toDouble() ?? newSl,
      target: (res['target'] as num?)?.toDouble() ?? position.target,
    );
  }

  @override
  Future<PositionModel> modifyTarget(
    PositionModel position,
    double newTarget,
  ) async {
    final res = await repository.modifyPositionLevels(
      position.id,
      target: newTarget,
    );
    await onMutated?.call();
    return position.copyWith(
      sl: (res['sl'] as num?)?.toDouble() ?? position.sl,
      target: (res['target'] as num?)?.toDouble() ?? newTarget,
    );
  }
}
