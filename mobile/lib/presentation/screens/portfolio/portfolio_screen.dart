import 'dart:async';
import 'package:flutter/material.dart';
import '../../../data/models/live_holdings_model.dart';
import '../../../data/models/portfolio_model.dart';
import '../../../data/repositories/live_holdings_repository.dart';
import '../../../data/repositories/paper_trading_repository.dart';
import '../../../data/repositories/portfolio_repository.dart';
import '../paper_trading/paper_trading_screen.dart';
import 'ai_portfolio_optimizer_screen.dart';
import 'position_detail_screen.dart';

class PortfolioScreen extends StatefulWidget {
  final PortfolioRepository? portfolioRepository;
  final LiveHoldingsRepository? liveHoldingsRepository;
  final PaperTradingRepository? paperTradingRepository;

  const PortfolioScreen({
    super.key,
    this.portfolioRepository,
    this.liveHoldingsRepository,
    this.paperTradingRepository,
  });

  @override
  State<PortfolioScreen> createState() => _PortfolioScreenState();
}

class _PortfolioScreenState extends State<PortfolioScreen>
    with SingleTickerProviderStateMixin {
  late final PortfolioRepository _paperRepository =
      widget.portfolioRepository ?? PortfolioRepository();
  late final LiveHoldingsRepository _liveRepository =
      widget.liveHoldingsRepository ?? LiveHoldingsRepository();
  late final PaperTradingRepository _paperActionsRepository =
      widget.paperTradingRepository ?? PaperTradingRepository();

  LiveHoldingsResponseModel? _liveData;
  bool _isLiveLoading = false;
  bool _isFetchingLive = false;
  String? _liveError;

  PortfolioResponseModel? _paperData;
  bool _isPaperLoading = false;
  bool _isFetchingPaper = false;
  String? _paperError;

  Timer? _autoRefreshTimer;
  late TabController _tabController;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 2, vsync: this);
    _fetchLiveHoldings();
    _fetchPaperPortfolio();
    _autoRefreshTimer = Timer.periodic(const Duration(seconds: 30), (_) {
      if (mounted) {
        _fetchLiveHoldings(silent: true);
        _fetchPaperPortfolio(silent: true);
      }
    });
  }

  @override
  void dispose() {
    _autoRefreshTimer?.cancel();
    _tabController.dispose();
    super.dispose();
  }

  static String _sanitizeError(Object error) {
    final raw = error
        .toString()
        .replaceFirst(RegExp(r'^Exception:\s*'), '')
        .trim();
    if (raw.isEmpty) {
      return 'Request failed. Please try again.';
    }
    final firstLine = raw.split('\n').first.trim();
    return firstLine.length > 180
        ? '${firstLine.substring(0, 180)}...'
        : firstLine;
  }

  Future<void> _fetchLiveHoldings({bool silent = false}) async {
    if (_isFetchingLive) return;
    _isFetchingLive = true;

    if (!silent) {
      setState(() {
        _isLiveLoading = true;
        _liveError = null;
      });
    }
    try {
      final data = await _liveRepository.fetchLiveHoldings();
      if (mounted) {
        setState(() {
          _liveData = data;
          _isLiveLoading = false;
          _liveError = null;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _liveData = null;
          _liveError = _sanitizeError(e);
          _isLiveLoading = false;
        });
      }
    } finally {
      _isFetchingLive = false;
    }
  }

  Future<void> _fetchPaperPortfolio({bool silent = false}) async {
    if (_isFetchingPaper) return;
    _isFetchingPaper = true;

    if (!silent) {
      setState(() {
        _isPaperLoading = true;
        _paperError = null;
      });
    }
    try {
      final data = await _paperRepository.getPortfolio();
      if (mounted) {
        setState(() {
          _paperData = data;
          _isPaperLoading = false;
          _paperError = null;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _paperError = _sanitizeError(e);
          _isPaperLoading = false;
        });
      }
    } finally {
      _isFetchingPaper = false;
    }
  }

  void _refreshActiveTab() {
    if (_tabController.index == 0) {
      _fetchLiveHoldings();
    } else {
      _fetchPaperPortfolio();
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: const Color(0xFF0B0E14),
      appBar: AppBar(
        backgroundColor: const Color(0xFF0B0E14),
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(6),
              decoration: BoxDecoration(
                gradient: const LinearGradient(
                  colors: [Colors.greenAccent, Colors.teal],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(Icons.pie_chart, color: Colors.black, size: 18),
            ),
            const SizedBox(width: 8),
            const Expanded(
              child: Text(
                'Portfolio',
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.note_alt_outlined),
            tooltip: 'Paper Trading Engine',
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(
                builder: (_) => const PaperTradingScreen(),
              ),
            ),
          ),
          IconButton(
            icon: const Icon(Icons.auto_graph),
            tooltip: 'AI Portfolio Optimizer',
            onPressed: () => Navigator.push(
              context,
              MaterialPageRoute(
                builder: (_) => const AiPortfolioOptimizerScreen(),
              ),
            ),
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            onPressed: _refreshActiveTab,
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          tabs: const [
            Tab(text: 'Live Portfolio'),
            Tab(text: 'Paper Portfolio'),
          ],
        ),
      ),
      body: TabBarView(
        controller: _tabController,
        children: [
          _buildLivePortfolioTab(),
          _buildPaperPortfolioTab(),
        ],
      ),
    );
  }

  Widget _buildLivePortfolioTab() {
    if (_isLiveLoading && _liveData == null) {
      return const Center(
        child: CircularProgressIndicator(color: Colors.greenAccent),
      );
    }

    if (_liveError != null) {
      return _buildStatusStateCard(
        icon: Icons.cloud_off_rounded,
        color: Colors.redAccent,
        title: 'Unable to load Live Portfolio',
        subtitle: _liveError!,
        buttonLabel: 'Retry Live',
        onRetry: _isLiveLoading ? null : () => _fetchLiveHoldings(),
      );
    }

    final resp = _liveData;
    if (resp == null) {
      return _buildStatusStateCard(
        icon: Icons.link_off_rounded,
        color: Colors.amberAccent,
        title: 'Live broker status unavailable',
        subtitle: 'Tap retry to check your live broker holdings.',
        buttonLabel: 'Retry Live',
        onRetry: _isLiveLoading ? null : () => _fetchLiveHoldings(),
      );
    }

    if (!resp.isVerifiedLive) {
      final status = (resp.status ?? '').toUpperCase();
      final msg = resp.message ?? '';
      final msgLower = msg.toLowerCase();

      if (status == 'BROKER_AUTH_ERROR' &&
          (msgLower.contains('401') || msgLower.contains('expired'))) {
        return _buildStatusStateCard(
          icon: Icons.lock_clock_rounded,
          color: Colors.orangeAccent,
          title: 'Paytm session token expired (HTTP 401)',
          subtitle:
              'Authentication required. Reconnect your Paytm broker session to view live holdings.',
          buttonLabel: 'Retry Live',
          onRetry: _isLiveLoading ? null : () => _fetchLiveHoldings(),
        );
      }

      if (status == 'BROKER_AUTH_ERROR' || status == 'BROKER_UNCONFIGURED') {
        return _buildStatusStateCard(
          icon: Icons.lock_outline_rounded,
          color: Colors.amberAccent,
          title: 'Paytm Money authentication required',
          subtitle: msg.isNotEmpty
              ? msg
              : 'Authenticate your live broker session to view verified holdings.',
          buttonLabel: 'Retry Live',
          onRetry: _isLiveLoading ? null : () => _fetchLiveHoldings(),
        );
      }

      if (resp.brokerConnected == false) {
        return _buildStatusStateCard(
          icon: Icons.link_off_rounded,
          color: Colors.amberAccent,
          title: 'Live broker disconnected',
          subtitle: msg.isNotEmpty
              ? msg
              : 'Connect your live broker to view holdings.',
          buttonLabel: 'Retry Live',
          onRetry: _isLiveLoading ? null : () => _fetchLiveHoldings(),
        );
      }

      return _buildStatusStateCard(
        icon: Icons.warning_amber_rounded,
        color: Colors.amberAccent,
        title: 'Live holdings unverified',
        subtitle:
            'Source: ${resp.source ?? 'UNKNOWN'} • Provider: ${resp.providerHealth ?? 'UNKNOWN'}',
        buttonLabel: 'Retry Live',
        onRetry: _isLiveLoading ? null : () => _fetchLiveHoldings(),
      );
    }

    final holdings = resp.holdings;
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        _buildSourceBanner(
          badgeText: 'LIVE BROKER',
          detailText:
              'Verified ${resp.activeBroker?.toUpperCase() ?? 'PAYTM'} Holdings • Provider: ${resp.providerHealth ?? 'HEALTHY'}',
          color: Colors.greenAccent,
        ),
        const SizedBox(height: 8),
        const Text(
          'Live Positions endpoint unavailable; showing verified Live Broker Holdings only.',
          style: TextStyle(color: Colors.white38, fontSize: 11),
        ),
        const SizedBox(height: 12),
        if (holdings.isEmpty)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 48),
            child: Center(
              child: Text(
                'No live holdings found in connected broker account.',
                style: TextStyle(color: Colors.grey),
              ),
            ),
          )
        else
          ...holdings.map(_buildLiveHoldingCard),
      ],
    );
  }

  Widget _buildLiveHoldingCard(LiveHoldingItemModel item) {
    final displayPnl = item.totalPnl ?? item.unrealizedPnl;
    return Card(
      color: const Color(0xFF161B22),
      margin: const EdgeInsets.only(bottom: 12),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14),
        side: BorderSide(color: Colors.greenAccent.withValues(alpha: 0.25)),
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Row(
                  children: [
                    Text(
                      item.symbol,
                      style: const TextStyle(
                        color: Colors.white,
                        fontWeight: FontWeight.bold,
                        fontSize: 16,
                      ),
                    ),
                    if (item.exchange != null) ...[
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 6,
                          vertical: 2,
                        ),
                        decoration: BoxDecoration(
                          color: Colors.white10,
                          borderRadius: BorderRadius.circular(4),
                        ),
                        child: Text(
                          item.exchange!,
                          style: const TextStyle(
                            color: Colors.white60,
                            fontSize: 10,
                          ),
                        ),
                      ),
                    ],
                  ],
                ),
                Text(
                  'LTP: ₹${item.ltp.toStringAsFixed(2)}',
                  style: const TextStyle(
                    color: Colors.cyanAccent,
                    fontWeight: FontWeight.bold,
                    fontSize: 13,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Text(
              'Qty: ${item.qty} • Avg Price: ₹${item.avgPrice.toStringAsFixed(2)}',
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
            if (displayPnl != null ||
                item.unrealizedPnl != null ||
                item.realizedPnl != null) ...[
              const SizedBox(height: 4),
              Text(
                [
                  if (item.unrealizedPnl != null)
                    'Unrealized P&L: ₹${item.unrealizedPnl!.toStringAsFixed(2)}',
                  if (item.realizedPnl != null)
                    'Realized P&L: ₹${item.realizedPnl!.toStringAsFixed(2)}',
                  if (item.unrealizedPnl == null &&
                      item.realizedPnl == null &&
                      item.totalPnl != null)
                    'Total P&L: ₹${item.totalPnl!.toStringAsFixed(2)}',
                ].join(' • '),
                style: TextStyle(
                  color: (displayPnl ?? 0) >= 0
                      ? Colors.greenAccent
                      : Colors.redAccent,
                  fontSize: 11,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildPaperPortfolioTab() {
    if (_isPaperLoading && _paperData == null) {
      return const Center(
        child: CircularProgressIndicator(color: Colors.amberAccent),
      );
    }

    if (_paperError != null && _paperData == null) {
      return _buildStatusStateCard(
        icon: Icons.error_outline,
        color: Colors.redAccent,
        title: 'Unable to load Paper Portfolio',
        subtitle: _paperError!,
        buttonLabel: 'Retry Paper',
        onRetry: _isPaperLoading ? null : () => _fetchPaperPortfolio(),
      );
    }

    final d = _paperData;
    if (d == null) {
      return _buildStatusStateCard(
        icon: Icons.inbox_outlined,
        color: Colors.grey,
        title: 'No Paper Portfolio data',
        subtitle: 'Tap retry to load Paper Trading portfolio.',
        buttonLabel: 'Retry Paper',
        onRetry: _isPaperLoading ? null : () => _fetchPaperPortfolio(),
      );
    }

    final s = d.summary;
    final overallPnl = s.realizedPnl + s.unrealizedPnl;

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        _buildSourceBanner(
          badgeText: 'PAPER TRADING',
          detailText: 'Simulated Portfolio • Source: Paper SQLite',
          color: Colors.amberAccent,
        ),
        const SizedBox(height: 12),
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(
              color: Colors.amberAccent.withValues(alpha: 0.3),
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'Paper Portfolio Equity',
                style: TextStyle(color: Colors.grey, fontSize: 12),
              ),
              const SizedBox(height: 4),
              Text(
                '₹${s.totalEquity.toStringAsFixed(2)}',
                style: const TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.bold,
                  fontSize: 24,
                ),
              ),
              const SizedBox(height: 12),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  _tile(
                    'Today P&L',
                    '₹${s.todayPnl.toStringAsFixed(2)}',
                    s.todayPnl >= 0 ? Colors.greenAccent : Colors.redAccent,
                  ),
                  _tile(
                    'Unrealized P&L',
                    '₹${s.unrealizedPnl.toStringAsFixed(2)}',
                    s.unrealizedPnl >= 0
                        ? Colors.greenAccent
                        : Colors.redAccent,
                  ),
                  _tile(
                    'Realized P&L',
                    '₹${s.realizedPnl.toStringAsFixed(2)}',
                    overallPnl >= 0 ? Colors.greenAccent : Colors.redAccent,
                  ),
                ],
              ),
              const Divider(color: Colors.white10, height: 24),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  _tile(
                    'Available Cash',
                    '₹${s.availableCash.toStringAsFixed(2)}',
                    Colors.white,
                  ),
                  _tile(
                    'Used Margin',
                    '₹${s.usedMargin.toStringAsFixed(2)}',
                    Colors.amberAccent,
                  ),
                  _tile(
                    'Return %',
                    '${s.overallReturnPct.toStringAsFixed(2)}%',
                    s.overallReturnPct >= 0
                        ? Colors.greenAccent
                        : Colors.redAccent,
                  ),
                ],
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        const Text(
          'Paper Open Positions',
          style: TextStyle(
            color: Colors.white,
            fontWeight: FontWeight.bold,
            fontSize: 15,
          ),
        ),
        const SizedBox(height: 8),
        if (d.openPositions.isEmpty)
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 24),
            child: Center(
              child: Text(
                'No open paper positions.',
                style: TextStyle(color: Colors.grey),
              ),
            ),
          )
        else
          ...d.openPositions.map((p) => _buildPaperPositionCard(context, p)),
      ],
    );
  }

  Widget _buildPaperPositionCard(BuildContext context, PositionModel p) {
    return Card(
      color: const Color(0xFF161B22),
      margin: const EdgeInsets.only(bottom: 12),
      child: ListTile(
        onTap: () {
          Navigator.push(
            context,
            MaterialPageRoute(
              builder: (_) => PositionDetailScreen(
                position: p,
                source: PositionSource.paper,
                paperActions: BackendPaperPositionActions(
                  repository: _paperActionsRepository,
                  onMutated: () => _fetchPaperPortfolio(silent: true),
                ),
              ),
            ),
          );
        },
        title: Text(
          '${p.symbol} (${p.direction.toUpperCase()})',
          style: const TextStyle(
            color: Colors.white,
            fontWeight: FontWeight.bold,
            fontSize: 15,
          ),
        ),
        subtitle: Text(
          'Qty: ${p.qty} • Entry: ₹${p.entryPrice.toStringAsFixed(2)} • MTM PnL: ₹${p.unrealizedPnl.toStringAsFixed(2)}\nSL: ₹${p.sl} • Target: ₹${p.target}',
          style: const TextStyle(color: Colors.white70, fontSize: 11),
        ),
        trailing: Text(
          '₹${p.cmp.toStringAsFixed(2)}',
          style: const TextStyle(
            color: Colors.cyanAccent,
            fontWeight: FontWeight.bold,
            fontSize: 14,
          ),
        ),
      ),
    );
  }

  Widget _buildSourceBanner({
    required String badgeText,
    required String detailText,
    required Color color,
  }) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.1),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: [
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
            decoration: BoxDecoration(
              color: color.withValues(alpha: 0.2),
              borderRadius: BorderRadius.circular(6),
            ),
            child: Text(
              badgeText,
              style: TextStyle(
                color: color,
                fontWeight: FontWeight.bold,
                fontSize: 10,
              ),
            ),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              detailText,
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildStatusStateCard({
    required IconData icon,
    required Color color,
    required String title,
    required String subtitle,
    required String buttonLabel,
    required VoidCallback? onRetry,
  }) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(icon, color: color, size: 44),
            const SizedBox(height: 12),
            Text(
              title,
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.bold,
                fontSize: 15,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              subtitle,
              textAlign: TextAlign.center,
              style: const TextStyle(color: Colors.grey, fontSize: 12),
            ),
            const SizedBox(height: 16),
            ElevatedButton.icon(
              onPressed: onRetry,
              icon: const Icon(Icons.refresh, size: 16),
              label: Text(buttonLabel),
            ),
          ],
        ),
      ),
    );
  }

  static Widget _tile(String label, String val, Color col) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(label, style: const TextStyle(color: Colors.grey, fontSize: 10)),
        const SizedBox(height: 2),
        Text(
          val,
          style: TextStyle(
            color: col,
            fontWeight: FontWeight.bold,
            fontSize: 13,
          ),
        ),
      ],
    );
  }
}
