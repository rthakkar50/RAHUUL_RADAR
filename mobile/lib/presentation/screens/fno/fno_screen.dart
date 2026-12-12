import 'package:flutter/material.dart';
import '../../../data/models/fno_model.dart';
import '../../../data/repositories/fno_repository.dart';

typedef FnoPositionsLoader = Future<List<FnoPositionModel>> Function();

class FnoScreen extends StatefulWidget {
  final FnoRepository? repository;
  final FnoPositionsLoader? positionsLoader;

  const FnoScreen({
    super.key,
    this.repository,
    this.positionsLoader,
  });

  @override
  State<FnoScreen> createState() => _FnoScreenState();
}

class _FnoScreenState extends State<FnoScreen>
    with SingleTickerProviderStateMixin {
  late final FnoRepository _repository = widget.repository ?? FnoRepository();
  FnoOverviewModel? _data;
  List<FnoPositionModel> _positions = const [];
  bool _isLoading = false;
  bool _isPositionsLoading = false;
  String? _error;
  String? _positionsError;
  String _selectedSymbol = 'NIFTY';
  late TabController _tabController;

  final List<String> _symbols = const [
    'NIFTY',
    'BANKNIFTY',
    'FINNIFTY',
    'MIDCPNIFTY',
    'SENSEX',
  ];

  @override
  void initState() {
    super.initState();
    _tabController = TabController(length: 6, vsync: this);
    _fetchFno();
    if (widget.positionsLoader != null) {
      _fetchPositions();
    }
  }

  @override
  void dispose() {
    _tabController.dispose();
    super.dispose();
  }

  Future<void> _fetchFno() async {
    setState(() {
      _isLoading = true;
      _error = null;
    });

    try {
      final data = await _repository.getFnoOverview(symbol: _selectedSymbol);
      if (mounted) {
        setState(() {
          _data = data;
          _error = data.errorMessage;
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

  Future<void> _fetchPositions() async {
    final loader = widget.positionsLoader;
    if (loader == null) return;
    setState(() {
      _isPositionsLoading = true;
      _positionsError = null;
    });
    try {
      final list = await loader();
      if (mounted) {
        setState(() {
          _positions = list;
          _isPositionsLoading = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _positions = const [];
          _positionsError = e.toString();
          _isPositionsLoading = false;
        });
      }
    }
  }

  String _fmtNum(
    double? value, {
    int decimals = 2,
    String prefix = '',
    String suffix = '',
  }) {
    if (value == null || !value.isFinite) return 'N/A';
    return '$prefix${value.toStringAsFixed(decimals)}$suffix';
  }

  bool get _hasVerifiedChain =>
      _data != null &&
      _data!.isVerifiedLive &&
      !_data!.isSynthetic &&
      _data!.optionChain.isNotEmpty;

  void _showOptionDetail(
    String title,
    OptionChainStrikeModel strikeRow,
    String type,
  ) {
    final isCall = type == 'CE';
    final premium = isCall ? strikeRow.callPrice : strikeRow.putPrice;
    final oi = isCall ? strikeRow.callOi : strikeRow.putOi;
    final iv = isCall ? strikeRow.callIv : strikeRow.putIv;
    final greeks = isCall ? strikeRow.callGreeks : strikeRow.putGreeks;
    final expiryLabel = _data?.expiryDate ?? 'N/A';
    final pcrLabel = _fmtNum(_data?.pcr, decimals: 2);
    final statusBadge = (_data?.isStale ?? false) ? 'STALE' : 'VERIFIED';

    showModalBottomSheet(
      context: context,
      isScrollControlled: true,
      backgroundColor: Theme.of(context).cardColor,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (sheetCtx) {
        final theme = Theme.of(sheetCtx);
        final colors = theme.colorScheme;
        final isDark = theme.brightness == Brightness.dark;
        final accent = isDark ? Colors.cyanAccent : colors.primary;

        return Padding(
          padding: const EdgeInsets.all(20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '$title ₹${strikeRow.strike.toStringAsFixed(0)} $type',
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: colors.onSurface,
                            fontWeight: FontWeight.bold,
                            fontSize: 18,
                          ),
                        ),
                        Text(
                          '$statusBadge • Expiry: $expiryLabel',
                          style: TextStyle(
                            color: (_data?.isStale ?? false)
                                ? Colors.orangeAccent
                                : (isDark
                                      ? Colors.greenAccent
                                      : Colors.green.shade700),
                            fontSize: 11,
                          ),
                        ),
                      ],
                    ),
                  ),
                  IconButton(
                    icon: Icon(
                      Icons.close,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                    onPressed: () => Navigator.pop(sheetCtx),
                  ),
                ],
              ),
              Divider(color: theme.dividerColor),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  _statBox(
                    colors,
                    'LTP Premium',
                    _fmtNum(premium, decimals: 2, prefix: '₹'),
                    accent,
                  ),
                  _statBox(
                    colors,
                    'OI Contracts',
                    _fmtNum(oi, decimals: 0),
                    isDark ? Colors.greenAccent : Colors.green.shade700,
                  ),
                  _statBox(
                    colors,
                    'Implied Vol (IV)',
                    _fmtNum(iv, decimals: 1, suffix: '%'),
                    isDark ? Colors.amberAccent : Colors.orange.shade800,
                  ),
                ],
              ),
              const SizedBox(height: 14),
              Text(
                'Option Greeks Suite',
                style: TextStyle(
                  color: colors.onSurface,
                  fontWeight: FontWeight.bold,
                  fontSize: 13,
                ),
              ),
              const SizedBox(height: 8),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  _greekBadge(
                    colors,
                    'Delta',
                    _fmtNum(greeks.delta, decimals: 2),
                    accent,
                  ),
                  _greekBadge(
                    colors,
                    'Gamma',
                    _fmtNum(greeks.gamma, decimals: 4),
                    isDark ? Colors.purpleAccent : Colors.purple.shade700,
                  ),
                  _greekBadge(
                    colors,
                    'Theta',
                    _fmtNum(greeks.theta, decimals: 1),
                    isDark ? Colors.redAccent : Colors.red.shade700,
                  ),
                  _greekBadge(
                    colors,
                    'Vega',
                    _fmtNum(greeks.vega, decimals: 1),
                    isDark ? Colors.amberAccent : Colors.orange.shade800,
                  ),
                ],
              ),
              const SizedBox(height: 14),
              Text(
                'PCR: $pcrLabel',
                style: TextStyle(
                  color: colors.onSurface.withValues(alpha: 0.75),
                  fontSize: 11,
                ),
              ),
              const SizedBox(height: 16),
              SizedBox(
                width: double.infinity,
                child: ElevatedButton.icon(
                  icon: const Icon(Icons.star_border, size: 16),
                  label: const Text('Option Watchlist Unavailable'),
                  onPressed: null,
                ),
              ),
            ],
          ),
        );
      },
    );
  }

  Widget _statBox(ColorScheme colors, String label, String val, Color col) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: TextStyle(
            color: colors.onSurface.withValues(alpha: 0.6),
            fontSize: 10,
          ),
        ),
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

  Widget _greekBadge(
    ColorScheme colors,
    String label,
    String val,
    Color col,
  ) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: col.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(6),
      ),
      child: Column(
        children: [
          Text(
            label,
            style: TextStyle(
              color: col,
              fontSize: 10,
              fontWeight: FontWeight.bold,
            ),
          ),
          Text(
            val,
            style: TextStyle(
              color: colors.onSurface,
              fontSize: 11,
              fontWeight: FontWeight.bold,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildUnavailableState({
    required IconData icon,
    required String title,
    required String subtitle,
    bool isError = false,
  }) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon,
              size: 36,
              color: isError
                  ? colors.error
                  : colors.onSurface.withValues(alpha: 0.45),
            ),
            const SizedBox(height: 12),
            Text(
              title,
              textAlign: TextAlign.center,
              style: TextStyle(
                color: isError ? colors.error : colors.onSurface,
                fontWeight: FontWeight.bold,
                fontSize: 14,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              subtitle,
              textAlign: TextAlign.center,
              style: TextStyle(
                color: colors.onSurface.withValues(alpha: 0.68),
                fontSize: 12,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildProvenanceBanner() {
    final data = _data;
    if (data == null || !data.isVerifiedLive) return const SizedBox.shrink();
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isStale = data.isStale;
    final bannerColor = isStale ? Colors.orange : Colors.green;
    final parts = <String>[
      isStale ? 'STALE DATA' : 'VERIFIED OPTION CHAIN',
      if (data.provider != null) 'Provider: ${data.provider}',
      if (data.timestamp != null) 'Time: ${data.timestamp}',
      if (data.expiryDate != null) 'Expiry: ${data.expiryDate}',
    ];

    return Container(
      width: double.infinity,
      margin: const EdgeInsets.fromLTRB(16, 12, 16, 4),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: bannerColor.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: bannerColor.withValues(alpha: 0.45)),
      ),
      child: Text(
        parts.join(' • '),
        style: TextStyle(
          color: colors.onSurface,
          fontSize: 11,
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }

  String _chainUnavailableSubtitle() {
    if (_error != null && _error!.isNotEmpty) {
      return _error!;
    }
    if (_data?.isSynthetic == true) {
      return 'Backend option-chain feed is synthetic/unverified and cannot be displayed as live market data.';
    }
    return 'No verified live option-chain data available for $_selectedSymbol.';
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final accent = isDark ? Colors.cyanAccent : colors.primary;

    return Scaffold(
      backgroundColor: theme.scaffoldBackgroundColor,
      appBar: AppBar(
        backgroundColor: theme.scaffoldBackgroundColor,
        title: Row(
          children: [
            Container(
              padding: const EdgeInsets.all(6),
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  colors: [
                    isDark ? Colors.purpleAccent : colors.primary,
                    Colors.deepPurple,
                  ],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.show_chart,
                color: Colors.white,
                size: 18,
              ),
            ),
            const SizedBox(width: 8),
            const Flexible(
              child: Text(
                'F&O Trading Center',
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
              ),
            ),
          ],
        ),
        actions: [
          DropdownButton<String>(
            value: _selectedSymbol,
            dropdownColor: theme.cardColor,
            underline: const SizedBox(),
            items: _symbols
                .map(
                  (s) => DropdownMenuItem(
                    value: s,
                    child: Text(
                      s,
                      style: TextStyle(
                        color: accent,
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ),
                )
                .toList(),
            onChanged: (v) {
              if (v != null) {
                setState(() => _selectedSymbol = v);
                _fetchFno();
              }
            },
          ),
          IconButton(
            icon: const Icon(Icons.refresh),
            onPressed: _isLoading ? null : _fetchFno,
          ),
        ],
        bottom: TabBar(
          controller: _tabController,
          isScrollable: true,
          tabs: const [
            Tab(text: 'Option Scanner'),
            Tab(text: 'Option Chain'),
            Tab(text: 'Greeks Hub'),
            Tab(text: 'Strategy Builder'),
            Tab(text: 'OI Analytics'),
            Tab(text: 'F&O Positions'),
          ],
        ),
      ),
      body: _buildBody(),
    );
  }

  Widget _buildBody() {
    if (_isLoading && _data == null) {
      return const Center(child: CircularProgressIndicator());
    }

    return TabBarView(
      controller: _tabController,
      children: [
        _buildOptionScannerTab(),
        _buildOptionChainTab(),
        _buildGreeksTab(),
        _buildStrategyBuilderTab(),
        _buildOiAnalyticsTab(),
        _buildPositionsTab(),
      ],
    );
  }

  Widget _buildOptionScannerTab() {
    if (!_hasVerifiedChain) {
      return _buildUnavailableState(
        icon: Icons.cloud_off_outlined,
        title: 'OPTION CHAIN UNAVAILABLE',
        subtitle: _chainUnavailableSubtitle(),
        isError: _error != null,
      );
    }

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final chain = _data!.optionChain;

    return Column(
      children: [
        _buildProvenanceBanner(),
        Expanded(
          child: ListView.builder(
            padding: const EdgeInsets.all(16),
            itemCount: chain.length,
            itemBuilder: (ctx, i) {
              final item = chain[i];
              return Card(
                color: theme.cardColor,
                margin: const EdgeInsets.only(bottom: 12),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(14),
                  side: BorderSide(
                    color: (isDark ? Colors.purpleAccent : colors.primary)
                        .withValues(alpha: 0.6),
                    width: 1,
                  ),
                ),
                child: InkWell(
                  borderRadius: BorderRadius.circular(14),
                  onTap: () => _showOptionDetail(_selectedSymbol, item, 'CE'),
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          mainAxisAlignment: MainAxisAlignment.spaceBetween,
                          children: [
                            Text(
                              '$_selectedSymbol ₹${item.strike.toStringAsFixed(0)} CE',
                              style: TextStyle(
                                color: colors.onSurface,
                                fontWeight: FontWeight.bold,
                                fontSize: 16,
                              ),
                            ),
                            if (item.buildupType != null)
                              Container(
                                padding: const EdgeInsets.symmetric(
                                  horizontal: 8,
                                  vertical: 3,
                                ),
                                decoration: BoxDecoration(
                                  color: Colors.green.withValues(alpha: 0.16),
                                  borderRadius: BorderRadius.circular(4),
                                ),
                                child: Text(
                                  item.buildupType!,
                                  style: TextStyle(
                                    color: isDark
                                        ? Colors.greenAccent
                                        : Colors.green.shade700,
                                    fontWeight: FontWeight.bold,
                                    fontSize: 11,
                                  ),
                                ),
                              ),
                          ],
                        ),
                        const SizedBox(height: 8),
                        Text(
                          'Premium LTP: ${_fmtNum(item.callPrice, decimals: 2, prefix: '₹')} • IV: ${_fmtNum(item.callIv, decimals: 1, suffix: '%')} • Delta: ${_fmtNum(item.callGreeks.delta, decimals: 2)}',
                          style: TextStyle(
                            color: isDark ? Colors.cyanAccent : colors.primary,
                            fontSize: 12,
                          ),
                        ),
                        Text(
                          'OI: ${_fmtNum(item.callOi, decimals: 0)} (Contracts)',
                          style: TextStyle(
                            color: colors.onSurface.withValues(alpha: 0.72),
                            fontSize: 11,
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              );
            },
          ),
        ),
      ],
    );
  }

  Widget _buildOptionChainTab() {
    if (!_hasVerifiedChain) {
      return _buildUnavailableState(
        icon: Icons.table_chart_outlined,
        title: 'OPTION CHAIN UNAVAILABLE',
        subtitle: _chainUnavailableSubtitle(),
        isError: _error != null,
      );
    }

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final chain = _data!.optionChain;
    final green = isDark ? Colors.greenAccent : Colors.green.shade700;
    final red = isDark ? Colors.redAccent : Colors.red.shade700;
    final accent = isDark ? Colors.cyanAccent : colors.primary;

    return Column(
      children: [
        _buildProvenanceBanner(),
        Expanded(
          child: SingleChildScrollView(
            scrollDirection: Axis.vertical,
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: DataTable(
                headingRowColor: WidgetStateProperty.all(theme.cardColor),
                columns: [
                  DataColumn(
                    label: Text(
                      'Call OI',
                      style: TextStyle(color: green, fontSize: 11),
                    ),
                  ),
                  DataColumn(
                    label: Text(
                      'Call LTP',
                      style: TextStyle(color: green, fontSize: 11),
                    ),
                  ),
                  DataColumn(
                    label: Text(
                      'Strike',
                      style: TextStyle(
                        color: accent,
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ),
                  DataColumn(
                    label: Text(
                      'Put LTP',
                      style: TextStyle(color: red, fontSize: 11),
                    ),
                  ),
                  DataColumn(
                    label: Text(
                      'Put OI',
                      style: TextStyle(color: red, fontSize: 11),
                    ),
                  ),
                ],
                rows: chain.map((row) {
                  return DataRow(
                    cells: [
                      DataCell(
                        Text(
                          _fmtNum(row.callOi, decimals: 0),
                          style: TextStyle(
                            color: colors.onSurface.withValues(alpha: 0.75),
                            fontSize: 11,
                          ),
                        ),
                      ),
                      DataCell(
                        Text(
                          _fmtNum(row.callPrice, decimals: 2, prefix: '₹'),
                          style: TextStyle(color: green, fontSize: 11),
                        ),
                      ),
                      DataCell(
                        InkWell(
                          onTap: () =>
                              _showOptionDetail(_selectedSymbol, row, 'CE'),
                          child: Text(
                            '₹${row.strike.toStringAsFixed(0)}',
                            style: TextStyle(
                              color: colors.onSurface,
                              fontWeight: FontWeight.bold,
                              fontSize: 12,
                            ),
                          ),
                        ),
                      ),
                      DataCell(
                        Text(
                          _fmtNum(row.putPrice, decimals: 2, prefix: '₹'),
                          style: TextStyle(color: red, fontSize: 11),
                        ),
                      ),
                      DataCell(
                        Text(
                          _fmtNum(row.putOi, decimals: 0),
                          style: TextStyle(
                            color: colors.onSurface.withValues(alpha: 0.75),
                            fontSize: 11,
                          ),
                        ),
                      ),
                    ],
                  );
                }).toList(),
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildGreeksTab() {
    if (!_hasVerifiedChain) {
      return _buildUnavailableState(
        icon: Icons.analytics_outlined,
        title: 'OPTION CHAIN UNAVAILABLE',
        subtitle: _chainUnavailableSubtitle(),
        isError: _error != null,
      );
    }

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final chain = _data!.optionChain;
    final accent = isDark ? Colors.cyanAccent : colors.primary;

    return Column(
      children: [
        _buildProvenanceBanner(),
        Expanded(
          child: SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: DataTable(
              columns: [
                DataColumn(
                  label: Text(
                    'Strike',
                    style: TextStyle(
                      color: accent,
                      fontSize: 11,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                ),
                const DataColumn(
                  label: Text('Call Delta', style: TextStyle(fontSize: 11)),
                ),
                const DataColumn(
                  label: Text('Call Gamma', style: TextStyle(fontSize: 11)),
                ),
                const DataColumn(
                  label: Text('Call Theta', style: TextStyle(fontSize: 11)),
                ),
                const DataColumn(
                  label: Text('Call Vega', style: TextStyle(fontSize: 11)),
                ),
                const DataColumn(
                  label: Text('Put Delta', style: TextStyle(fontSize: 11)),
                ),
                const DataColumn(
                  label: Text('IV %', style: TextStyle(fontSize: 11)),
                ),
              ],
              rows: chain.map((row) {
                return DataRow(
                  cells: [
                    DataCell(
                      Text(
                        '₹${row.strike.toStringAsFixed(0)}',
                        style: TextStyle(
                          color: colors.onSurface,
                          fontWeight: FontWeight.bold,
                          fontSize: 11,
                        ),
                      ),
                    ),
                    DataCell(
                      Text(
                        _fmtNum(row.callGreeks.delta, decimals: 2),
                        style: const TextStyle(fontSize: 11),
                      ),
                    ),
                    DataCell(
                      Text(
                        _fmtNum(row.callGreeks.gamma, decimals: 4),
                        style: const TextStyle(fontSize: 11),
                      ),
                    ),
                    DataCell(
                      Text(
                        _fmtNum(row.callGreeks.theta, decimals: 1),
                        style: const TextStyle(fontSize: 11),
                      ),
                    ),
                    DataCell(
                      Text(
                        _fmtNum(row.callGreeks.vega, decimals: 1),
                        style: const TextStyle(fontSize: 11),
                      ),
                    ),
                    DataCell(
                      Text(
                        _fmtNum(row.putGreeks.delta, decimals: 2),
                        style: const TextStyle(fontSize: 11),
                      ),
                    ),
                    DataCell(
                      Text(
                        _fmtNum(row.callIv, decimals: 1, suffix: '%'),
                        style: TextStyle(color: accent, fontSize: 11),
                      ),
                    ),
                  ],
                );
              }).toList(),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildStrategyBuilderTab() {
    return _buildUnavailableState(
      icon: Icons.layers_outlined,
      title: 'STRATEGY DATA UNAVAILABLE',
      subtitle:
          'No verified live F&O strategy engine is connected. Static strategy templates and simulated previews are disabled.',
    );
  }

  Widget _buildOiAnalyticsTab() {
    if (!_hasVerifiedChain) {
      return _buildUnavailableState(
        icon: Icons.bar_chart_outlined,
        title: 'OPTION CHAIN UNAVAILABLE',
        subtitle: _chainUnavailableSubtitle(),
        isError: _error != null,
      );
    }

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;
    final pcrVal = _data!.pcr;
    final maxPainVal = _data!.maxPain;
    final spotVal = _data!.spotPrice;
    final regime = pcrVal == null
        ? 'N/A'
        : (pcrVal >= 1.2
              ? 'BULLISH ACCUMULATION'
              : (pcrVal <= 0.8 ? 'BEARISH DISTRIBUTION' : 'NEUTRAL RANGE'));
    final regColor = pcrVal == null
        ? colors.onSurface.withValues(alpha: 0.65)
        : (pcrVal >= 1.2
              ? (isDark ? Colors.greenAccent : Colors.green.shade700)
              : (pcrVal <= 0.8
                    ? (isDark ? Colors.redAccent : Colors.red.shade700)
                    : (isDark ? Colors.amberAccent : Colors.orange.shade800)));

    return Column(
      children: [
        _buildProvenanceBanner(),
        Padding(
          padding: const EdgeInsets.all(16),
          child: Container(
            width: double.infinity,
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: theme.cardColor,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(color: theme.dividerColor),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  'Open Interest (OI) Market Regime — $_selectedSymbol',
                  style: TextStyle(
                    color: colors.onSurface,
                    fontWeight: FontWeight.bold,
                    fontSize: 15,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  'Put-Call Ratio (PCR): ${_fmtNum(pcrVal, decimals: 2)} ($regime)',
                  style: TextStyle(
                    color: regColor,
                    fontWeight: FontWeight.bold,
                    fontSize: 12,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  'Spot CMP: ${_fmtNum(spotVal, decimals: 2, prefix: '₹')} • Max Pain Strike: ${_fmtNum(maxPainVal, decimals: 0, prefix: '₹')}',
                  style: TextStyle(
                    color: isDark ? Colors.cyanAccent : colors.primary,
                    fontSize: 12,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  'Expiry: ${_data!.expiryDate ?? "N/A"}',
                  style: TextStyle(
                    color: colors.onSurface.withValues(alpha: 0.72),
                    fontSize: 11,
                  ),
                ),
              ],
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildPositionsTab() {
    if (_isPositionsLoading) {
      return const Center(child: CircularProgressIndicator());
    }
    if (_positionsError != null) {
      return _buildUnavailableState(
        icon: Icons.error_outline,
        title: 'F&O POSITIONS ERROR',
        subtitle: _positionsError!,
        isError: true,
      );
    }
    if (_positions.isEmpty) {
      return _buildUnavailableState(
        icon: Icons.account_balance_wallet_outlined,
        title: 'NO VERIFIED F&O POSITIONS / DATA UNAVAILABLE',
        subtitle:
            'No verified live or paper F&O positions source is connected.',
      );
    }

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final isDark = theme.brightness == Brightness.dark;

    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: _positions.length,
      itemBuilder: (ctx, i) {
        final pos = _positions[i];
        final pnl = pos.pnl;
        final pnlColor = pnl == null
            ? colors.onSurface.withValues(alpha: 0.65)
            : (pnl >= 0
                  ? (isDark ? Colors.greenAccent : Colors.green.shade700)
                  : (isDark ? Colors.redAccent : Colors.red.shade700));
        return Card(
          color: theme.cardColor,
          margin: const EdgeInsets.only(bottom: 12),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: BorderSide(color: theme.dividerColor),
          ),
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Flexible(
                      child: Row(
                        children: [
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 6,
                              vertical: 2,
                            ),
                            decoration: BoxDecoration(
                              color: (pos.isPaper ? Colors.amber : Colors.green)
                                  .withValues(alpha: 0.16),
                              borderRadius: BorderRadius.circular(4),
                            ),
                            child: Text(
                              pos.isPaper ? 'PAPER' : 'LIVE',
                              style: TextStyle(
                                fontSize: 10,
                                fontWeight: FontWeight.bold,
                                color: pos.isPaper
                                    ? Colors.amber.shade700
                                    : Colors.green.shade700,
                              ),
                            ),
                          ),
                          const SizedBox(width: 8),
                          Flexible(
                            child: Text(
                              pos.symbol,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(
                                color: colors.onSurface,
                                fontWeight: FontWeight.bold,
                                fontSize: 15,
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                    Text(
                      pnl != null
                          ? '${pnl >= 0 ? '+' : ''}₹${pnl.toStringAsFixed(2)}'
                          : 'P&L: N/A',
                      style: TextStyle(
                        color: pnlColor,
                        fontWeight: FontWeight.bold,
                        fontSize: 14,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Text(
                  'Qty: ${pos.quantity} • Avg Price: ${_fmtNum(pos.avgPrice, decimals: 2, prefix: '₹')} • LTP: ${_fmtNum(pos.ltp, decimals: 2, prefix: '₹')}',
                  style: TextStyle(
                    color: colors.onSurface.withValues(alpha: 0.72),
                    fontSize: 11,
                  ),
                ),
                const SizedBox(height: 10),
                const Row(
                  mainAxisAlignment: MainAxisAlignment.end,
                  children: [
                    OutlinedButton(
                      onPressed: null,
                      child: Text(
                        'Exit Position Unavailable',
                        style: TextStyle(fontSize: 11),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}
