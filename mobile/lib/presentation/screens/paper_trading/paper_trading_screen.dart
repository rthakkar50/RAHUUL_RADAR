import 'package:flutter/material.dart';
import '../../../data/models/paper_trading_api_models.dart';
import '../../../data/models/portfolio_model.dart';
import '../../../data/repositories/paper_trading_repository.dart';
import '../portfolio/position_detail_screen.dart';

class PaperTradingScreen extends StatefulWidget {
  final PaperTradingRepository? repository;

  const PaperTradingScreen({super.key, this.repository});

  @override
  State<PaperTradingScreen> createState() => _PaperTradingScreenState();
}

class _PaperTradingScreenState extends State<PaperTradingScreen>
    with SingleTickerProviderStateMixin {
  late TabController _tabController;
  late final PaperTradingRepository _repository;

  bool _isRefreshing = false;

  bool _accountLoading = true;
  String? _accountError;
  bool _accountUnavailable = false;
  PaperAccountModel? _account;

  bool _positionsLoading = true;
  String? _positionsError;
  bool _positionsUnavailable = false;
  PaperPositionsResponseModel? _positions;

  bool _journalLoading = true;
  String? _journalError;
  bool _journalUnavailable = false;
  PaperJournalResponseModel? _journal;

  bool _perfLoading = true;
  String? _perfError;
  bool _perfUnavailable = false;
  PaperPerformanceModel? _performance;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 4, vsync: this);
    _repository = widget.repository ?? PaperTradingRepository();
    _loadAll();
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  Future<void> _loadAll() async {
    if (_isRefreshing) return;
    _isRefreshing = true;
    try {
      await Future.wait([
        _loadAccount(),
        _loadPositions(),
        _loadJournal(),
        _loadPerformance(),
      ]);
    } finally {
      _isRefreshing = false;
    }
  }

  Future<void> _loadAccount() async {
    if (!mounted) return;
    setState(() {
      _accountLoading = true;
      _accountError = null;
      _accountUnavailable = false;
    });
    try {
      final data = await _repository.getAccount();
      if (!mounted) return;
      setState(() {
        _account = data;
        _accountLoading = false;
      });
    } on PaperTradingUnavailableException {
      if (!mounted) return;
      setState(() {
        _accountLoading = false;
        _accountUnavailable = true;
        _accountError = 'Paper account is currently unavailable (503).';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _accountLoading = false;
        _accountUnavailable = false;
        _accountError = 'Unable to load paper account.';
      });
    }
  }

  Future<void> _loadPositions() async {
    if (!mounted) return;
    setState(() {
      _positionsLoading = true;
      _positionsError = null;
      _positionsUnavailable = false;
    });
    try {
      final data = await _repository.getPositions();
      if (!mounted) return;
      setState(() {
        _positions = data;
        _positionsLoading = false;
      });
    } on PaperTradingUnavailableException {
      if (!mounted) return;
      setState(() {
        _positionsLoading = false;
        _positionsUnavailable = true;
        _positionsError = 'Paper positions are currently unavailable (503).';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _positionsLoading = false;
        _positionsUnavailable = false;
        _positionsError = 'Unable to load paper positions.';
      });
    }
  }

  Future<void> _loadJournal() async {
    if (!mounted) return;
    setState(() {
      _journalLoading = true;
      _journalError = null;
      _journalUnavailable = false;
    });
    try {
      final data = await _repository.getJournal();
      if (!mounted) return;
      setState(() {
        _journal = data;
        _journalLoading = false;
      });
    } on PaperTradingUnavailableException {
      if (!mounted) return;
      setState(() {
        _journalLoading = false;
        _journalUnavailable = true;
        _journalError = 'Paper journal is currently unavailable (503).';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _journalLoading = false;
        _journalUnavailable = false;
        _journalError = 'Unable to load paper journal.';
      });
    }
  }

  Future<void> _loadPerformance() async {
    if (!mounted) return;
    setState(() {
      _perfLoading = true;
      _perfError = null;
      _perfUnavailable = false;
    });
    try {
      final data = await _repository.getPerformance();
      if (!mounted) return;
      setState(() {
        _performance = data;
        _perfLoading = false;
      });
    } on PaperTradingUnavailableException {
      if (!mounted) return;
      setState(() {
        _perfLoading = false;
        _perfUnavailable = true;
        _perfError = 'Paper performance is currently unavailable (503).';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _perfLoading = false;
        _perfUnavailable = false;
        _perfError = 'Unable to load paper performance.';
      });
    }
  }

  String _formatCurrency(double? value) {
    if (value == null) return '—';
    final prefix = value < 0 ? '-' : '';
    return '$prefix₹${value.abs().toStringAsFixed(2)}';
  }

  String _formatSignedCurrency(double? value) {
    if (value == null) return '—';
    final prefix = value > 0 ? '+' : (value < 0 ? '-' : '');
    return '$prefix₹${value.abs().toStringAsFixed(2)}';
  }

  String _formatPercent(double? value) {
    if (value == null) return '—';
    return '${value.toStringAsFixed(2)}%';
  }

  String _formatNumber(double? value) {
    if (value == null) return '—';
    return value.toStringAsFixed(2);
  }

  String _formatInt(int? value) {
    if (value == null) return '—';
    return value.toString();
  }

  Color _pnlColor(double? value) {
    if (value == null) return Colors.white;
    if (value > 0) return Colors.greenAccent;
    if (value < 0) return Colors.redAccent;
    return Colors.white70;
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
                  colors: [Colors.tealAccent, Colors.teal],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.note_alt_outlined,
                color: Colors.black,
                size: 18,
              ),
            ),
            const SizedBox(width: 8),
            const Text(
              'Paper Trading Engine',
              style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
            ),
          ],
        ),
        actions: [
          IconButton(
            tooltip: 'Refresh Paper Trading',
            icon: const Icon(Icons.refresh, color: Colors.tealAccent),
            onPressed: _loadAll,
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          indicatorColor: Colors.tealAccent,
          labelColor: Colors.tealAccent,
          unselectedLabelColor: Colors.grey,
          isScrollable: true,
          tabs: const [
            Tab(text: 'Portfolio'),
            Tab(text: 'Orders'),
            Tab(text: 'Journal'),
            Tab(text: 'Analytics'),
          ],
        ),
      ),
      body: TabBarView(
        controller: _tabController,
        children: [
          _buildPortfolioTab(),
          _buildOrdersTab(),
          _buildJournalTab(),
          _buildAnalyticsTab(),
        ],
      ),
    );
  }

  Widget _buildSectionErrorBanner({
    required String message,
    required bool isUnavailable,
    required VoidCallback onRetry,
  }) {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(
          color: isUnavailable
              ? Colors.amberAccent.withValues(alpha: 0.4)
              : Colors.redAccent.withValues(alpha: 0.4),
        ),
      ),
      child: Row(
        children: [
          Icon(
            isUnavailable ? Icons.cloud_off : Icons.error_outline,
            color: isUnavailable ? Colors.amberAccent : Colors.redAccent,
            size: 20,
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              message,
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
          ),
          TextButton(
            onPressed: onRetry,
            child: const Text(
              'Retry',
              style: TextStyle(
                color: Colors.tealAccent,
                fontWeight: FontWeight.bold,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildPortfolioTab() {
    return RefreshIndicator(
      onRefresh: _loadAll,
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildBalanceCard(),
            const SizedBox(height: 16),
            _buildVirtualPositionsCard(),
          ],
        ),
      ),
    );
  }

  Widget _buildBalanceCard() {
    if (_accountLoading && _account == null) {
      return Container(
        padding: const EdgeInsets.all(24),
        decoration: BoxDecoration(
          color: const Color(0xFF161B22),
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: Colors.white10),
        ),
        child: const Center(
          child: CircularProgressIndicator(color: Colors.tealAccent),
        ),
      );
    }

    if (_accountError != null && _account == null) {
      return _buildSectionErrorBanner(
        message: _accountError!,
        isUnavailable: _accountUnavailable,
        onRetry: _loadAccount,
      );
    }

    final acc = _account;
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.white10),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'Virtual Account Balance',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              Text(
                'PAPER TRADING ONLY (ZERO REAL MONEY)',
                style: TextStyle(
                  color: Colors.tealAccent,
                  fontSize: 9,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Row(
            children: [
              Text(
                _formatCurrency(acc?.totalEquity),
                style: const TextStyle(
                  fontSize: 22,
                  fontWeight: FontWeight.bold,
                  color: Colors.white,
                ),
              ),
              const Spacer(),
              const Icon(Icons.verified, color: Colors.tealAccent, size: 20),
            ],
          ),
          const SizedBox(height: 12),
          const Divider(color: Colors.white10, height: 1),
          const SizedBox(height: 12),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _subTile('Buying Power', _formatCurrency(acc?.buyingPower)),
              _subTile('Used Margin', _formatCurrency(acc?.usedMargin)),
              _subTile(
                'Paper P&L',
                _formatSignedCurrency(acc?.dailyPnl),
                col: _pnlColor(acc?.dailyPnl),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _subTile('Available Cash', _formatCurrency(acc?.availableCash)),
              _subTile(
                'Realized P&L',
                _formatSignedCurrency(acc?.realizedPnl),
                col: _pnlColor(acc?.realizedPnl),
              ),
              _subTile(
                'Return',
                _formatPercent(acc?.overallReturnPct),
                col: _pnlColor(acc?.overallReturnPct),
              ),
            ],
          ),
          if (_accountError != null) ...[
            const SizedBox(height: 12),
            _buildSectionErrorBanner(
              message: _accountError!,
              isUnavailable: _accountUnavailable,
              onRetry: _loadAccount,
            ),
          ],
        ],
      ),
    );
  }

  Widget _subTile(String label, String val, {Color col = Colors.white}) {
    return Column(
      children: [
        Text(label, style: const TextStyle(color: Colors.grey, fontSize: 10)),
        const SizedBox(height: 2),
        Text(
          val,
          style: TextStyle(
            color: col,
            fontWeight: FontWeight.bold,
            fontSize: 12,
          ),
        ),
      ],
    );
  }

  Widget _buildVirtualPositionsCard() {
    if (_positionsLoading && _positions == null) {
      return Container(
        padding: const EdgeInsets.all(24),
        decoration: BoxDecoration(
          color: const Color(0xFF161B22),
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: Colors.white10),
        ),
        child: const Center(
          child: CircularProgressIndicator(color: Colors.tealAccent),
        ),
      );
    }

    if (_positionsError != null && _positions == null) {
      return _buildSectionErrorBanner(
        message: _positionsError!,
        isUnavailable: _positionsUnavailable,
        onRetry: _loadPositions,
      );
    }

    final openPositions = _positions?.openPositions ?? const [];
    final closedPositions = _positions?.closedPositions ?? const [];

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.white10),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Virtual Positions (Paper Trading)',
            style: TextStyle(
              fontWeight: FontWeight.bold,
              fontSize: 15,
              color: Colors.white,
            ),
          ),
          const SizedBox(height: 10),
          if (openPositions.isEmpty)
            const Text(
              'No open positions',
              style: TextStyle(color: Colors.grey, fontSize: 12),
            )
          else
            ...openPositions.map(_buildOpenPositionRow),
          if (closedPositions.isNotEmpty) ...[
            const SizedBox(height: 14),
            const Divider(color: Colors.white10, height: 1),
            const SizedBox(height: 12),
            Text(
              'Closed Positions (${closedPositions.length})',
              style: const TextStyle(
                fontWeight: FontWeight.bold,
                fontSize: 13,
                color: Colors.white70,
              ),
            ),
            const SizedBox(height: 8),
            ...closedPositions.map(_buildClosedPositionRow),
          ],
          if (_positionsError != null) ...[
            const SizedBox(height: 12),
            _buildSectionErrorBanner(
              message: _positionsError!,
              isUnavailable: _positionsUnavailable,
              onRetry: _loadPositions,
            ),
          ],
        ],
      ),
    );
  }

  PositionModel _toPositionModel(PaperPositionModel pos) {
    final entry = pos.entryPrice ?? 0.0;
    final sl = pos.sl ?? 0.0;
    final target = pos.target ?? 0.0;
    final risk = sl > 0 ? (entry - sl).abs() : 0.0;
    final reward = target > 0 ? (target - entry).abs() : 0.0;
    final rr = (risk > 0 && reward > 0)
        ? '1 : ${(reward / risk).toStringAsFixed(2)}'
        : 'N/A';
    return PositionModel(
      id: pos.id ?? '',
      symbol: pos.symbol ?? '',
      direction: pos.direction ?? 'BUY',
      exchange: 'NSE',
      qty: pos.qty ?? 0,
      entryPrice: entry,
      cmp: pos.cmp ?? entry,
      sl: sl,
      target: target,
      unrealizedPnl: pos.unrealizedPnl ?? 0.0,
      usedMargin: pos.usedMargin ?? (entry * (pos.qty ?? 0)),
      entryTime: pos.entryTime?.toString() ?? '',
      riskReward: rr,
      status: pos.status ?? 'OPEN',
    );
  }

  void _openPositionDetail(PaperPositionModel pos) {
    Navigator.push(
      context,
      MaterialPageRoute(
        builder: (_) => PositionDetailScreen(
          position: _toPositionModel(pos),
          source: PositionSource.paper,
          paperActions: BackendPaperPositionActions(
            repository: _repository,
            onMutated: () => _loadAll(),
          ),
        ),
      ),
    );
  }

  Widget _buildOpenPositionRow(PaperPositionModel pos) {
    final symbol = pos.symbol ?? '—';
    final direction = pos.direction ?? '—';
    final qty = _formatInt(pos.qty);
    final status = pos.status ?? 'OPEN';
    return InkWell(
      onTap: () => _openPositionDetail(pos),
      borderRadius: BorderRadius.circular(8),
      child: Padding(
        padding: const EdgeInsets.only(bottom: 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Text(
                  '$symbol ($direction) • Qty: $qty',
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                Row(
                  children: [
                    Text(
                      _formatSignedCurrency(pos.unrealizedPnl),
                      style: TextStyle(
                        color: _pnlColor(pos.unrealizedPnl),
                        fontWeight: FontWeight.bold,
                        fontSize: 13,
                      ),
                    ),
                    const SizedBox(width: 4),
                    const Icon(Icons.chevron_right, size: 16, color: Colors.grey),
                  ],
                ),
              ],
            ),
            const SizedBox(height: 2),
            Text(
              '$status • Entry: ${_formatCurrency(pos.entryPrice)} • CMP: ${_formatCurrency(pos.cmp)} • SL: ${_formatCurrency(pos.sl)} • Tgt: ${_formatCurrency(pos.target)}',
              style: const TextStyle(color: Colors.grey, fontSize: 11),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildClosedPositionRow(PaperPositionModel pos) {
    final symbol = pos.symbol ?? '—';
    final direction = pos.direction ?? '—';
    final qty = _formatInt(pos.qty);
    final status = pos.status ?? 'CLOSED';
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                '$symbol ($direction) • Qty: $qty',
                style: const TextStyle(
                  color: Colors.white70,
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                ),
              ),
              Text(
                _formatSignedCurrency(pos.realizedPnl),
                style: TextStyle(
                  color: _pnlColor(pos.realizedPnl),
                  fontWeight: FontWeight.bold,
                  fontSize: 13,
                ),
              ),
            ],
          ),
          const SizedBox(height: 2),
          Text(
            '$status • Entry: ${_formatCurrency(pos.entryPrice)} • Exit: ${_formatCurrency(pos.exitPrice)}',
            style: const TextStyle(color: Colors.grey, fontSize: 11),
          ),
        ],
      ),
    );
  }

  Widget _buildOrdersTab() {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: Colors.white10),
          ),
          child: const Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Paper Order Execution (Read-Only)',
                style: TextStyle(
                  color: Colors.tealAccent,
                  fontWeight: FontWeight.bold,
                  fontSize: 14,
                ),
              ),
              SizedBox(height: 8),
              Text(
                'Paper order placement is disabled in this read-only view. No live or simulated orders are dispatched from this tab.',
                style: TextStyle(color: Colors.white70, fontSize: 12),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildJournalTab() {
    if (_journalLoading && _journal == null) {
      return const Center(
        child: CircularProgressIndicator(color: Colors.tealAccent),
      );
    }

    if (_journalError != null && _journal == null) {
      return ListView(
        padding: const EdgeInsets.all(16),
        children: [
          _buildSectionErrorBanner(
            message: _journalError!,
            isUnavailable: _journalUnavailable,
            onRetry: _loadJournal,
          ),
        ],
      );
    }

    final entries = _journal?.journalEntries ?? const [];
    if (entries.isEmpty) {
      return RefreshIndicator(
        onRefresh: _loadJournal,
        child: ListView(
          padding: const EdgeInsets.all(16),
          children: const [
            Center(
              child: Padding(
                padding: EdgeInsets.symmetric(vertical: 32),
                child: Text(
                  'No paper journal entries',
                  style: TextStyle(color: Colors.grey, fontSize: 13),
                ),
              ),
            ),
          ],
        ),
      );
    }

    return RefreshIndicator(
      onRefresh: _loadJournal,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (_journalError != null) ...[
            _buildSectionErrorBanner(
              message: _journalError!,
              isUnavailable: _journalUnavailable,
              onRetry: _loadJournal,
            ),
            const SizedBox(height: 12),
          ],
          ...entries.map(_journalTile),
        ],
      ),
    );
  }

  Widget _journalTile(PaperJournalEntryModel entry) {
    final sym = entry.symbol ?? '—';
    final sig = entry.signal ?? '—';
    final status = entry.result ?? '—';
    final date = entry.tradeDate ?? '—';
    final qty = _formatInt(entry.qty);
    final metaParts = <String>[
      if (entry.strategy != null) entry.strategy!,
      if (entry.sector != null) entry.sector!,
      if (entry.exitReason != null) entry.exitReason!,
    ];
    final subtitle = metaParts.isEmpty
        ? 'Qty: $qty • Entry: ${_formatCurrency(entry.entryPrice)} • Exit: ${_formatCurrency(entry.exitPrice)} • $date'
        : '${metaParts.join(' • ')} • $date';

    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: Colors.white10),
      ),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  '$sym ($sig)',
                  style: const TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.bold,
                    fontSize: 14,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  subtitle,
                  style: const TextStyle(color: Colors.grey, fontSize: 11),
                ),
              ],
            ),
          ),
          const SizedBox(width: 12),
          Column(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Text(
                _formatSignedCurrency(entry.pnl),
                style: TextStyle(
                  color: _pnlColor(entry.pnl),
                  fontWeight: FontWeight.bold,
                  fontSize: 13,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                status,
                style: const TextStyle(
                  color: Colors.tealAccent,
                  fontSize: 10,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildAnalyticsTab() {
    if (_perfLoading && _performance == null) {
      return const Center(
        child: CircularProgressIndicator(color: Colors.tealAccent),
      );
    }

    if (_perfError != null && _performance == null) {
      return ListView(
        padding: const EdgeInsets.all(16),
        children: [
          _buildSectionErrorBanner(
            message: _perfError!,
            isUnavailable: _perfUnavailable,
            onRetry: _loadPerformance,
          ),
        ],
      );
    }

    final perf = _performance;
    return RefreshIndicator(
      onRefresh: _loadPerformance,
      child: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          if (_perfError != null) ...[
            _buildSectionErrorBanner(
              message: _perfError!,
              isUnavailable: _perfUnavailable,
              onRetry: _loadPerformance,
            ),
            const SizedBox(height: 12),
          ],
          _statGrid(perf),
          const SizedBox(height: 16),
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: const Color(0xFF161B22),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(color: Colors.white10),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Paper Trade Summary',
                  style: TextStyle(
                    color: Colors.white,
                    fontWeight: FontWeight.bold,
                    fontSize: 15,
                  ),
                ),
                const SizedBox(height: 12),
                Text(
                  '• Total / Closed / Open: ${_formatInt(perf?.totalTrades)} / ${_formatInt(perf?.closedTrades)} / ${_formatInt(perf?.openTrades)}',
                  style: const TextStyle(
                    color: Colors.tealAccent,
                    fontSize: 12,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  '• Avg Winner / Avg Loser: ${_formatCurrency(perf?.averageWinner)} / ${_formatCurrency(perf?.averageLoser)}',
                  style: const TextStyle(color: Colors.white70, fontSize: 12),
                ),
                const SizedBox(height: 6),
                Text(
                  '• Sharpe / Sortino Ratio: ${_formatNumber(perf?.sharpeRatio)} / ${_formatNumber(perf?.sortinoRatio)}',
                  style: const TextStyle(color: Colors.white70, fontSize: 12),
                ),
                const SizedBox(height: 8),
                const Text(
                  'Sector, time-of-day, and holding-period breakdowns are unavailable.',
                  style: TextStyle(color: Colors.grey, fontSize: 11),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _statGrid(PaperPerformanceModel? perf) {
    return GridView.count(
      crossAxisCount: 2,
      shrinkWrap: true,
      physics: const NeverScrollableScrollPhysics(),
      crossAxisSpacing: 12,
      mainAxisSpacing: 12,
      childAspectRatio: 2.2,
      children: [
        _statBox('Win Rate', _formatPercent(perf?.winRate), Colors.greenAccent),
        _statBox(
          'Profit Factor',
          _formatNumber(perf?.profitFactor),
          Colors.tealAccent,
        ),
        _statBox('Expectancy', _formatCurrency(perf?.expectancy), Colors.white),
        _statBox(
          'Max Drawdown',
          _formatPercent(perf?.maximumDrawdown),
          Colors.amberAccent,
        ),
      ],
    );
  }

  Widget _statBox(String label, String val, Color col) {
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: Colors.white10),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisAlignment: MainAxisAlignment.center,
        children: [
          Text(label, style: const TextStyle(color: Colors.grey, fontSize: 11)),
          const SizedBox(height: 4),
          Text(
            val,
            style: TextStyle(
              color: col,
              fontWeight: FontWeight.bold,
              fontSize: 16,
            ),
          ),
        ],
      ),
    );
  }
}
