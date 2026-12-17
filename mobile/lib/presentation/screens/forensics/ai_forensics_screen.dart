import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import '../../../data/repositories/trade_forensics_repository.dart';

class AiForensicsScreen extends StatefulWidget {
  const AiForensicsScreen({super.key, this.httpClient});

  final http.Client? httpClient;

  @override
  State<AiForensicsScreen> createState() => _AiForensicsScreenState();
}

class _AiForensicsScreenState extends State<AiForensicsScreen>
    with SingleTickerProviderStateMixin {
  final TradeForensicsRepository _repo = TradeForensicsRepository();
  late TabController _tabController;

  bool _isLoading = true;
  String? _error;
  TradeForensicsResponseModel? _data;

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 4, vsync: this);
    _fetchData();
  }

  Future<void> _fetchData() async {
    setState(() {
      _isLoading = true;
      _error = null;
    });

    try {
      final res = await _repo.getForensicsData(client: widget.httpClient);
      if (mounted) {
        setState(() {
          _data = res;
          _isLoading = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _error = e.toString();
          _isLoading = false;
        });
      }
    }
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final records = _data?.trades ?? [];
    final timeline = _data?.evolutionTimeline ?? _repo.getEvolutionTimeline();
    final topRecord = records.isNotEmpty ? records.first : null;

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
                  colors: [Colors.purpleAccent, Colors.cyanAccent],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.psychology_alt,
                color: Colors.black,
                size: 18,
              ),
            ),
            const SizedBox(width: 8),
            const Text(
              'AI Forensics & Learning Hub',
              style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh, color: Colors.cyanAccent),
            onPressed: _fetchData,
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          tabs: const [
            Tab(text: 'Learning'),
            Tab(text: 'Forensics'),
            Tab(text: 'Replay'),
            Tab(text: 'Evolution'),
          ],
        ),
      ),
      body: _isLoading
          ? const Center(child: CircularProgressIndicator(color: Colors.cyanAccent))
          : _error != null
              ? Center(
                  child: Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      const Icon(Icons.error_outline, color: Colors.redAccent, size: 48),
                      const SizedBox(height: 12),
                      Text('Error loading Forensics data: $_error', style: const TextStyle(color: Colors.white70)),
                      const SizedBox(height: 16),
                      ElevatedButton(
                        onPressed: _fetchData,
                        style: ElevatedButton.styleFrom(backgroundColor: Colors.cyanAccent),
                        child: const Text('Retry', style: TextStyle(color: Colors.black)),
                      ),
                    ],
                  ),
                )
              : RefreshIndicator(
                  onRefresh: _fetchData,
                  color: Colors.cyanAccent,
                  backgroundColor: const Color(0xFF161B22),
                  child: TabBarView(
                    controller: _tabController,
                    children: [
                      _buildLearningDashboardTab(),
                      records.isEmpty
                          ? _buildEmptyStateWidget()
                          : _buildForensicsListTab(records),
                      topRecord == null
                          ? _buildEmptyStateWidget()
                          : _buildTradeReplayTab(topRecord),
                      _buildEvolutionTimelineTab(timeline),
                    ],
                  ),
                ),
    );
  }

  Widget _buildEmptyStateWidget() {
    return Center(
      child: Column(
        mainAxisAlignment: MainAxisAlignment.center,
        children: const [
          Icon(Icons.query_stats, color: Colors.white38, size: 64),
          SizedBox(height: 16),
          Text(
            'No Completed Journal Trades Available',
            style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.bold),
          ),
          SizedBox(height: 8),
          Text(
            'Execute paper or broker trades to populate AI forensics analytics.',
            style: TextStyle(color: Colors.white54, fontSize: 13),
          ),
        ],
      ),
    );
  }

  Widget _buildLearningDashboardTab() {
    final summary = _data?.aiLearningSummary ?? const [];
    final evolution = _data?.evolutionTimeline ?? const [];
    final latestAcc = evolution.isNotEmpty ? evolution.last.accuracyPct : 0.0;
    final hasData = summary.isNotEmpty || evolution.isNotEmpty;

    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: Colors.purpleAccent.withValues(alpha: 0.4)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  const Text(
                    'AI Calibration Accuracy',
                    style: TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 14,
                    ),
                  ),
                  Text(
                    evolution.isNotEmpty
                        ? '${latestAcc.toStringAsFixed(1)}%'
                        : 'UNAVAILABLE',
                    style: TextStyle(
                      color: evolution.isNotEmpty ? Colors.greenAccent : Colors.white54,
                      fontWeight: FontWeight.bold,
                      fontSize: 13,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 12),
              LinearProgressIndicator(
                value: (latestAcc / 100.0).clamp(0.0, 1.0),
                color: Colors.greenAccent,
                backgroundColor: Colors.white10,
                minHeight: 8,
              ),
              const SizedBox(height: 12),
              Text(
                hasData
                    ? summary.map((s) => '• $s').join('\n')
                    : 'No trade forensics summary available.',
                style: const TextStyle(color: Colors.white70, fontSize: 12, height: 1.4),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _buildForensicsListTab(List<TradeForensicRecordModel> records) {
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: records.length,
      itemBuilder: (ctx, i) {
        final rec = records[i];
        final isWin = rec.outcome == 'WIN';
        final col = isWin ? Colors.greenAccent : Colors.redAccent;

        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          child: Padding(
            padding: const EdgeInsets.all(14.0),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text(
                      '${rec.symbol} (${rec.signal}) — ${rec.tradeId}',
                      style: TextStyle(
                        color: col,
                        fontWeight: FontWeight.bold,
                        fontSize: 14,
                      ),
                    ),
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 8,
                        vertical: 4,
                      ),
                      decoration: BoxDecoration(
                        color: col.withValues(alpha: 0.15),
                        borderRadius: BorderRadius.circular(6),
                      ),
                      child: Text(
                        rec.outcome,
                        style: TextStyle(
                          color: col,
                          fontSize: 11,
                          fontWeight: FontWeight.bold,
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Text(
                  'Strategy: ${rec.strategy} • Sector: ${rec.sector} • Regime: ${rec.marketRegime}',
                  style: const TextStyle(color: Colors.white70, fontSize: 11),
                ),
                const SizedBox(height: 4),
                Text(
                  'PnL: ₹${rec.pnl.toStringAsFixed(2)} (${rec.pnlPct}%) • R: ${rec.rMultiple} • AI Score: ${rec.masterAiScore}',
                  style: const TextStyle(color: Colors.grey, fontSize: 11),
                ),
                const Divider(color: Colors.white10),
                Text(
                  'Root Cause: ${rec.failureRootCause}',
                  style: const TextStyle(
                    color: Colors.amberAccent,
                    fontSize: 11,
                    fontWeight: FontWeight.bold,
                  ),
                ),
                Text(
                  'Lesson: ${rec.lessonLearned}',
                  style: const TextStyle(
                    color: Colors.cyanAccent,
                    fontSize: 11,
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  Widget _buildTradeReplayTab(TradeForensicRecordModel rec) {
    return ListView(
      padding: const EdgeInsets.all(16),
      children: [
        Container(
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(
            color: const Color(0xFF161B22),
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: Colors.cyanAccent.withValues(alpha: 0.4)),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Module 7 — Historical Trade Replay Simulator: ${rec.tradeId}',
                style: const TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.bold,
                  fontSize: 14,
                ),
              ),
              const SizedBox(height: 12),
              _replayRow(
                'Symbol & Signal',
                '${rec.symbol} ${rec.signal}',
                Colors.greenAccent,
              ),
              _replayRow(
                'Entry Price',
                '₹${rec.entryPrice.toStringAsFixed(2)}',
                Colors.white,
              ),
              _replayRow(
                'Exit Target Price',
                '₹${rec.exitPrice.toStringAsFixed(2)}',
                Colors.cyanAccent,
              ),
              _replayRow(
                'PnL Achieved',
                '+₹${rec.pnl.toStringAsFixed(2)} (${rec.pnlPct}%)',
                Colors.greenAccent,
              ),
              _replayRow(
                'Master AI Score at Entry',
                '${rec.masterAiScore} / 100',
                Colors.purpleAccent,
              ),
              _replayRow('Market Regime', rec.marketRegime, Colors.amberAccent),
              const Divider(color: Colors.white10),
              const Text(
                'AI Post-Trade Retrospective Lesson:',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              const SizedBox(height: 4),
              Text(
                rec.lessonLearned,
                style: const TextStyle(
                  color: Colors.cyanAccent,
                  fontSize: 12,
                  fontWeight: FontWeight.bold,
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _replayRow(String label, String val, Color col) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 3.0),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(label, style: const TextStyle(color: Colors.grey, fontSize: 11)),
          Text(
            val,
            style: TextStyle(
              color: col,
              fontWeight: FontWeight.bold,
              fontSize: 12,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildEvolutionTimelineTab(List<AiEvolutionMetricsModel> timeline) {
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: timeline.length,
      itemBuilder: (ctx, i) {
        final ev = timeline[i];
        final isLatest = i == timeline.length - 1;

        return Card(
          color: const Color(0xFF161B22),
          margin: const EdgeInsets.only(bottom: 12),
          child: ListTile(
            title: Row(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Text(
                  ev.version,
                  style: TextStyle(
                    color: isLatest ? Colors.cyanAccent : Colors.white,
                    fontWeight: FontWeight.bold,
                    fontSize: 14,
                  ),
                ),
                if (isLatest)
                  Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 6,
                      vertical: 2,
                    ),
                    decoration: BoxDecoration(
                      color: Colors.cyanAccent.withValues(alpha: 0.2),
                      borderRadius: BorderRadius.circular(4),
                    ),
                    child: const Text(
                      'ACTIVE',
                      style: TextStyle(
                        color: Colors.cyanAccent,
                        fontSize: 9,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ),
              ],
            ),
            subtitle: Text(
              'Accuracy: ${ev.accuracyPct}% • Profit Factor: ${ev.profitFactor} • Max DD: ${ev.maxDrawdownPct}% • Latency: ${ev.avgLatencyMs}ms',
              style: const TextStyle(color: Colors.grey, fontSize: 11),
            ),
          ),
        );
      },
    );
  }
}
