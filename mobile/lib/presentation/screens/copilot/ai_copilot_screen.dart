import 'package:flutter/material.dart';
import '../../../data/models/scan_result_model.dart';
import '../../../data/repositories/scanner_repository.dart';
import '../../../data/repositories/ai_master_decision_engine.dart';

class AiCopilotScreen extends StatefulWidget {
  const AiCopilotScreen({super.key, this.scannerRepository});

  final ScannerRepository? scannerRepository;

  @override
  State<AiCopilotScreen> createState() => _AiCopilotScreenState();
}

class _AiCopilotScreenState extends State<AiCopilotScreen> {
  final AiMasterDecisionEngine _masterAiEngine = AiMasterDecisionEngine();
  List<ScanResultModel> _scans = [];
  ScanResultModel? _selectedScan;
  MasterDecisionModel? _masterDecision;
  bool _isLoading = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _fetchData();
  }

  Future<void> _fetchData() async {
    setState(() {
      _isLoading = true;
      _error = null;
    });
    try {
      final repo = widget.scannerRepository ?? ScannerRepository();
      final res = await repo.getSwingScans();
      final scans = res.qualifiedResults;
      if (!mounted) return;
      setState(() {
        _scans = scans;
        if (scans.isNotEmpty) {
          _selectedScan = scans.first;
          _masterDecision = _masterAiEngine.evaluateStock(scans.first);
        }
        _isLoading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e.toString();
        _isLoading = false;
      });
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
                  colors: [Colors.cyanAccent, Colors.blueAccent],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(Icons.psychology, color: Colors.black, size: 18),
            ),
            const SizedBox(width: 8),
            const Expanded(
              child: Text(
                'AI Market Copilot',
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 16),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            icon: const Icon(Icons.refresh, color: Colors.cyanAccent),
            onPressed: _isLoading ? null : _fetchData,
          ),
        ],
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
                      Text(
                        'Error loading Copilot data: $_error',
                        textAlign: TextAlign.center,
                        style: const TextStyle(color: Colors.white70),
                      ),
                      const SizedBox(height: 16),
                      ElevatedButton(
                        onPressed: _fetchData,
                        child: const Text('Retry'),
                      ),
                    ],
                  ),
                )
              : SingleChildScrollView(
                  padding: const EdgeInsets.all(16),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Container(
                        width: double.infinity,
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: const Color(0xFF141A28),
                          borderRadius: BorderRadius.circular(12),
                          border: Border.all(
                            color: Colors.cyanAccent.withValues(alpha: 0.3),
                          ),
                        ),
                        child: const Text(
                          'Conversational Copilot chat & static macro cards are disabled. Showing live scanner evaluation only.',
                          style: TextStyle(color: Colors.white70, fontSize: 12),
                        ),
                      ),
                      const SizedBox(height: 16),
                      if (_selectedScan != null) ...[
                        _buildStockSelector(),
                        const SizedBox(height: 16),
                        _buildCopilotDecisionCard(_selectedScan!),
                      ] else
                        const Center(
                          child: Text(
                            'No qualified scanner setups available for AI evaluation.',
                            style: TextStyle(color: Colors.white54),
                          ),
                        ),
                    ],
                  ),
                ),
    );
  }

  Widget _buildStockSelector() {
    return SizedBox(
      height: 40,
      child: ListView.builder(
        scrollDirection: Axis.horizontal,
        itemCount: _scans.length,
        itemBuilder: (ctx, i) {
          final s = _scans[i];
          final isSelected = s.symbol == _selectedScan?.symbol;
          return GestureDetector(
            onTap: () {
              setState(() {
                _selectedScan = s;
                _masterDecision = _masterAiEngine.evaluateStock(s);
              });
            },
            child: Container(
              margin: const EdgeInsets.only(right: 8),
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
              decoration: BoxDecoration(
                color: isSelected ? Colors.cyanAccent : const Color(0xFF161B22),
                borderRadius: BorderRadius.circular(20),
                border: Border.all(color: isSelected ? Colors.cyanAccent : Colors.white10),
              ),
              child: Center(
                child: Text(
                  s.symbol,
                  style: TextStyle(
                    color: isSelected ? Colors.black : Colors.white,
                    fontWeight: FontWeight.bold,
                    fontSize: 12,
                  ),
                ),
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _buildCopilotDecisionCard(ScanResultModel scan) {
    final decision = _masterDecision;
    if (decision == null) return const SizedBox();

    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: const Color(0xFF141A28),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.cyanAccent.withValues(alpha: 0.4)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(scan.symbol, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.bold, fontSize: 16)),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(color: Colors.cyanAccent.withValues(alpha: 0.15), borderRadius: BorderRadius.circular(6), border: Border.all(color: Colors.cyanAccent)),
                child: Text('DECISION: ${decision.masterSignal}', style: const TextStyle(color: Colors.cyanAccent, fontWeight: FontWeight.w800, fontSize: 11)),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            decision.rationaleBullets.isNotEmpty ? '• ${decision.rationaleBullets.join('\n• ')}' : '${scan.symbol} qualified because Trend and Volume are fully aligned.',
            style: const TextStyle(color: Colors.white70, fontSize: 11, height: 1.4),
          ),
        ],
      ),
    );
  }
}
