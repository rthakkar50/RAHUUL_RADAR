import 'dart:async';
import 'package:flutter/material.dart';
import '../../../core/broker/paytm_oauth_service.dart';
import '../../../data/models/broker_connector_model.dart';
import '../../../data/repositories/broker_orchestrator.dart';

class BrokerSettingsScreen extends StatefulWidget {
  final PaytmOAuthService? oauthService;
  final BrokerOrchestrator? orchestrator;

  const BrokerSettingsScreen({super.key, this.oauthService, this.orchestrator});

  @override
  State<BrokerSettingsScreen> createState() => _BrokerSettingsScreenState();
}

class _BrokerSettingsScreenState extends State<BrokerSettingsScreen>
    with WidgetsBindingObserver {
  late final BrokerOrchestrator _orchestrator;
  late final PaytmOAuthService _oauthService;
  Timer? _pollTimer;
  PaytmOAuthPhase? _lastOAuthPhase;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _orchestrator = widget.orchestrator ?? BrokerOrchestrator();
    _oauthService = widget.oauthService ?? PaytmOAuthService.instance;
    _lastOAuthPhase = _oauthService.phase;
    _orchestrator.addListener(_onOrchestratorChanged);
    _oauthService.addListener(_onOAuthChanged);
    if (_oauthService.isPending) {
      _startPolling();
    }
    _refreshLiveBrokerData();
  }

  @override
  void dispose() {
    _stopPolling();
    _orchestrator.removeListener(_onOrchestratorChanged);
    _oauthService.removeListener(_onOAuthChanged);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  void _onOrchestratorChanged() {
    if (!mounted) return;
    setState(() {});
  }

  void _refreshLiveBrokerData() {
    if (_orchestrator.brokersState != BrokerDataFetchState.loading) {
      unawaited(_orchestrator.fetchBrokersStatus());
    }
    if (_orchestrator.auditLogsState != BrokerDataFetchState.loading) {
      unawaited(_orchestrator.fetchAuditLogs());
    }
    if (_orchestrator.fundsState != BrokerDataFetchState.loading) {
      unawaited(_orchestrator.fetchBrokerFunds());
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      if (_oauthService.isPending) {
        unawaited(_oauthService.checkStatus());
        _startPolling();
      }
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.inactive ||
        state == AppLifecycleState.hidden) {
      _stopPolling();
    }
  }

  void _onOAuthChanged() {
    if (!mounted) return;
    final currentPhase = _oauthService.phase;
    if (_oauthService.isPending) {
      _startPolling();
    } else {
      _stopPolling();
    }
    if (_lastOAuthPhase != currentPhase &&
        (currentPhase == PaytmOAuthPhase.connectedAndVerified ||
            currentPhase == PaytmOAuthPhase.authenticatedMissingClientId)) {
      _refreshLiveBrokerData();
    }
    _lastOAuthPhase = currentPhase;
    setState(() {});
  }

  void _startPolling() {
    if (_pollTimer != null && _pollTimer!.isActive) return;
    _pollTimer = Timer.periodic(PaytmOAuthService.defaultPollInterval, (_) {
      if (_oauthService.isPending) {
        unawaited(_oauthService.checkStatus());
      } else {
        _stopPolling();
      }
    });
  }

  void _stopPolling() {
    _pollTimer?.cancel();
    _pollTimer = null;
  }

  Future<void> _handleLoginTap() async {
    final started = await _oauthService.startOAuth();
    if (started && mounted) {
      _startPolling();
    }
  }

  @override
  Widget build(BuildContext context) {
    final brokers = _orchestrator.getAvailableBrokers();
    final active = brokers.firstWhere(
      (b) => b.isDefault,
      orElse: () => brokers.first,
    );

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
                  colors: [Colors.amberAccent, Colors.orangeAccent],
                ),
                borderRadius: BorderRadius.circular(8),
              ),
              child: const Icon(
                Icons.hub_outlined,
                color: Colors.black,
                size: 18,
              ),
            ),
            const SizedBox(width: 8),
            const Text(
              'Broker Orchestrator Hub',
              style: TextStyle(fontWeight: FontWeight.bold, fontSize: 18),
            ),
          ],
        ),
        actions: [
          IconButton(
            key: const Key('broker_hub_refresh_button'),
            tooltip: 'Refresh Broker Status',
            onPressed: _refreshLiveBrokerData,
            icon: const Icon(Icons.refresh),
          ),
        ],
      ),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            _buildPaytmLiveOAuthCard(),
            const SizedBox(height: 16),
            _buildActiveBrokerCard(active),
            const SizedBox(height: 16),
            _buildAccountSummaryCard(),
            const SizedBox(height: 16),
            _buildFailoverCard(),
            const SizedBox(height: 16),
            _buildMultiBrokerConnectorsList(brokers),
            const SizedBox(height: 16),
            _buildAuditLogsCard(),
          ],
        ),
      ),
    );
  }

  Widget _buildPaytmLiveOAuthCard() {
    final phase = _oauthService.phase;
    final Color statusColor;
    final IconData statusIcon;
    switch (phase) {
      case PaytmOAuthPhase.connectedAndVerified:
        statusColor = Colors.greenAccent;
        statusIcon = Icons.verified_user;
      case PaytmOAuthPhase.authenticatedMissingClientId:
        statusColor = Colors.orangeAccent;
        statusIcon = Icons.warning_amber_rounded;
      case PaytmOAuthPhase.loginPending:
        statusColor = Colors.cyanAccent;
        statusIcon = Icons.hourglass_top_rounded;
      case PaytmOAuthPhase.loginFailed:
        statusColor = Colors.redAccent;
        statusIcon = Icons.error_outline;
      case PaytmOAuthPhase.notConnected:
        statusColor = Colors.grey;
        statusIcon = Icons.link_off;
    }

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(
          color: statusColor.withValues(alpha: 0.5),
          width: 1.2,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Row(
                children: [
                  Icon(statusIcon, color: statusColor, size: 20),
                  const SizedBox(width: 8),
                  const Text(
                    'Paytm Money Live OAuth',
                    style: TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 15,
                    ),
                  ),
                ],
              ),
              Flexible(
                child: Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 8,
                    vertical: 4,
                  ),
                  decoration: BoxDecoration(
                    color: statusColor.withValues(alpha: 0.15),
                    borderRadius: BorderRadius.circular(6),
                  ),
                  child: Text(
                    _oauthService.statusLabel,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: statusColor,
                      fontSize: 10,
                      fontWeight: FontWeight.bold,
                    ),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            _oauthService.userMessage,
            style: const TextStyle(color: Colors.white70, fontSize: 12),
          ),
          const SizedBox(height: 12),
          Wrap(
            spacing: 10,
            runSpacing: 8,
            children: [
              ElevatedButton.icon(
                key: const Key('paytm_oauth_login_button'),
                onPressed: _oauthService.isStarting ? null : _handleLoginTap,
                icon: _oauthService.isStarting
                    ? const SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : const Icon(Icons.login, size: 16),
                label: Text(
                  _oauthService.isStarting
                      ? 'Opening Paytm...'
                      : 'Login with Paytm Money',
                ),
                style: ElevatedButton.styleFrom(
                  backgroundColor: Colors.amberAccent,
                  foregroundColor: Colors.black,
                ),
              ),
              if (_oauthService.transactionId != null &&
                  (_oauthService.isPending ||
                      _oauthService.lastCheckHadNetworkError))
                OutlinedButton.icon(
                  key: const Key('paytm_oauth_check_status_button'),
                  onPressed: _oauthService.isCheckingStatus
                      ? null
                      : () => unawaited(_oauthService.checkStatus()),
                  icon: const Icon(Icons.refresh, size: 16),
                  label: const Text('Check Status'),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: Colors.cyanAccent,
                    side: const BorderSide(color: Colors.cyanAccent),
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildActiveBrokerCard(BrokerInfoModel active) {
    final brokersState = _orchestrator.brokersState;
    final String badgeText;
    final Color badgeColor;

    if (brokersState == BrokerDataFetchState.loading) {
      badgeText = 'LOADING...';
      badgeColor = Colors.cyanAccent;
    } else if (brokersState == BrokerDataFetchState.authRequired ||
        active.apiHealth == 'AUTH_REQUIRED') {
      badgeText = 'AUTH REQUIRED';
      badgeColor = Colors.orangeAccent;
    } else if (brokersState == BrokerDataFetchState.error ||
        brokersState == BrokerDataFetchState.unavailable ||
        brokersState == BrokerDataFetchState.initial) {
      badgeText = 'UNAVAILABLE';
      badgeColor = Colors.grey;
    } else if (active.status == BrokerConnectionStatus.connected &&
        active.isActive) {
      badgeText = 'CONNECTED';
      badgeColor = Colors.greenAccent;
    } else if (active.status == BrokerConnectionStatus.degraded) {
      badgeText = 'DEGRADED';
      badgeColor = Colors.amberAccent;
    } else {
      badgeText = 'DISCONNECTED';
      badgeColor = Colors.redAccent;
    }

    final latencyText = _orchestrator.lastLatencyMs != null
        ? '${_orchestrator.lastLatencyMs} ms'
        : 'Unavailable';

    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: const Color(0xFF161B22),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(
          color: badgeColor.withValues(alpha: 0.4),
          width: 1.2,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Row(
                children: [
                  Icon(
                    active.isActive ? Icons.verified : Icons.hub_outlined,
                    color: badgeColor,
                    size: 20,
                  ),
                  const SizedBox(width: 8),
                  Text(
                    active.name,
                    style: const TextStyle(
                      color: Colors.white,
                      fontWeight: FontWeight.bold,
                      fontSize: 16,
                    ),
                  ),
                ],
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
                decoration: BoxDecoration(
                  color: badgeColor.withValues(alpha: 0.15),
                  borderRadius: BorderRadius.circular(6),
                ),
                child: Text(
                  badgeText,
                  style: TextStyle(
                    color: badgeColor,
                    fontSize: 10,
                    fontWeight: FontWeight.bold,
                  ),
                ),
              ),
            ],
          ),
          if (_orchestrator.brokersError != null) ...[
            const SizedBox(height: 8),
            Text(
              _orchestrator.brokersError!,
              style: const TextStyle(color: Colors.orangeAccent, fontSize: 11),
            ),
          ],
          const SizedBox(height: 12),
          const Divider(color: Colors.white10, height: 1),
          const SizedBox(height: 12),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _infoTile('Latency', latencyText, Colors.cyanAccent),
              _infoTile('API Health', active.apiHealth, badgeColor),
              _infoTile('Last Sync', active.lastSync, Colors.amberAccent),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _infoTile(
                'Account',
                _orchestrator.activeMaskedAccountId ?? 'Unavailable',
                Colors.white70,
              ),
              _infoTile(
                'Token Expiry',
                _orchestrator.activeTokenExpiresAt ?? 'Expiry Unavailable',
                Colors.white70,
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _infoTile(String label, String val, Color col) {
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

  String _formatFundsAmount(double? val, String currency) {
    if (val == null || !val.isFinite) return '--';
    final prefix = currency.trim().toUpperCase() == 'INR'
        ? '₹'
        : '${currency.trim()} ';
    return '$prefix${val.toStringAsFixed(2)}';
  }

  String _formatFundsAsOf(double? epochSeconds) {
    if (epochSeconds == null || !epochSeconds.isFinite || epochSeconds <= 0) {
      return '--';
    }
    final dt = DateTime.fromMillisecondsSinceEpoch(
      (epochSeconds * 1000).round(),
      isUtc: true,
    ).toLocal();
    final hh = dt.hour.toString().padLeft(2, '0');
    final mm = dt.minute.toString().padLeft(2, '0');
    final ss = dt.second.toString().padLeft(2, '0');
    return '$hh:$mm:$ss';
  }

  Widget _buildAccountSummaryCard() {
    final fundsState = _orchestrator.fundsState;
    final resp = _orchestrator.fundsResponse;

    Widget content;
    if (fundsState == BrokerDataFetchState.loading) {
      content = const Row(
        children: [
          SizedBox(
            width: 16,
            height: 16,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
          SizedBox(width: 10),
          Text(
            'Loading live broker funds...',
            style: TextStyle(color: Colors.white70, fontSize: 12),
          ),
        ],
      );
    } else if (fundsState == BrokerDataFetchState.authRequired ||
        resp?.status == 'UNAUTHENTICATED') {
      content = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Broker Authentication Required',
            style: TextStyle(
              color: Colors.orangeAccent,
              fontSize: 12,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            resp?.message ??
                _orchestrator.fundsError ??
                'Authenticate with the active broker to view live funds.',
            style: const TextStyle(color: Colors.white70, fontSize: 11),
          ),
        ],
      );
    } else if (resp?.status == 'UNSUPPORTED' ||
        resp?.reasonCode == 'UNSUPPORTED_BROKER_FUNDS') {
      content = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Live Funds Not Supported',
            style: TextStyle(
              color: Colors.amberAccent,
              fontSize: 12,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            resp?.message ??
                _orchestrator.fundsError ??
                'Live funds are not supported by this broker.',
            style: const TextStyle(color: Colors.white70, fontSize: 11),
          ),
        ],
      );
    } else if (fundsState == BrokerDataFetchState.error ||
        resp?.status == 'ERROR') {
      content = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Live Broker Funds Error',
            style: TextStyle(
              color: Colors.redAccent,
              fontSize: 12,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            _orchestrator.fundsError ??
                resp?.message ??
                'Unable to load live broker funds.',
            style: const TextStyle(color: Colors.white70, fontSize: 11),
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            key: const Key('broker_funds_retry_button'),
            onPressed: () => unawaited(_orchestrator.fetchBrokerFunds()),
            icon: const Icon(Icons.refresh, size: 14),
            label: const Text('Retry'),
          ),
        ],
      );
    } else if (fundsState == BrokerDataFetchState.loaded &&
        resp != null &&
        resp.available &&
        resp.status == 'OK') {
      final curr = resp.currency;
      final providerText = resp.provider ?? 'UNKNOWN';
      content = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                'Live Funds ($providerText • $curr)',
                style: const TextStyle(
                  color: Colors.greenAccent,
                  fontSize: 12,
                  fontWeight: FontWeight.bold,
                ),
              ),
              Text(
                'As of: ${_formatFundsAsOf(resp.asOf)}',
                style: const TextStyle(color: Colors.white70, fontSize: 10),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _infoTile(
                'Available Cash',
                _formatFundsAmount(resp.availableCash, curr),
                Colors.cyanAccent,
              ),
              _infoTile(
                'Used Margin',
                _formatFundsAmount(resp.usedMargin, curr),
                Colors.amberAccent,
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              _infoTile(
                'Available Margin',
                _formatFundsAmount(resp.availableMargin, curr),
                Colors.greenAccent,
              ),
              _infoTile(
                'Buying Power',
                _formatFundsAmount(resp.buyingPower, curr),
                Colors.white,
              ),
            ],
          ),
        ],
      );
    } else {
      content = Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text(
            'Live Broker Funds: Unavailable',
            style: TextStyle(
              color: Colors.amberAccent,
              fontSize: 12,
              fontWeight: FontWeight.bold,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            resp?.message ??
                _orchestrator.fundsError ??
                'Live broker funds are currently unavailable. Paper portfolio values are not shown here.',
            style: const TextStyle(color: Colors.white70, fontSize: 11),
          ),
        ],
      );
    }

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
            'Module 4 — Unified Account Manager',
            style: TextStyle(
              fontWeight: FontWeight.bold,
              fontSize: 14,
              color: Colors.white,
            ),
          ),
          const SizedBox(height: 10),
          content,
        ],
      ),
    );
  }

  Widget _buildFailoverCard() {
    final brokers = _orchestrator.liveBrokers;
    final activeName =
        _orchestrator.activeBrokerName?.toUpperCase() ?? 'Unavailable';
    final activeLive = brokers.where(
      (b) =>
          b.name.toLowerCase() ==
          (_orchestrator.activeBrokerName ?? '').toLowerCase(),
    );
    final activeHealth = activeLive.isNotEmpty
        ? activeLive.first.health
        : 'UNAVAILABLE';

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
            'Module 6 — Failover Readiness Framework',
            style: TextStyle(
              fontWeight: FontWeight.bold,
              fontSize: 14,
              color: Colors.white,
            ),
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              const Text(
                'Primary Broker:',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              Text(
                '$activeName ($activeHealth)',
                style: TextStyle(
                  color: activeHealth == 'ONLINE'
                      ? Colors.greenAccent
                      : Colors.amberAccent,
                  fontWeight: FontWeight.bold,
                  fontSize: 11,
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              const Text(
                'Standby Configuration:',
                style: TextStyle(color: Colors.grey, fontSize: 11),
              ),
              Text(
                (_orchestrator.secondaryBrokerStatus == null ||
                        _orchestrator.secondaryBrokerStatus == 'NOT_CONFIGURED')
                    ? 'Not Configured'
                    : _orchestrator.secondaryBrokerStatus!,
                style: const TextStyle(
                  color: Colors.white70,
                  fontWeight: FontWeight.bold,
                  fontSize: 11,
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildMultiBrokerConnectorsList(List<BrokerInfoModel> brokers) {
    final state = _orchestrator.brokersState;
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
            'Module 2 — Multi-Broker Connector Registry',
            style: TextStyle(
              fontWeight: FontWeight.bold,
              fontSize: 14,
              color: Colors.white,
            ),
          ),
          const SizedBox(height: 10),
          if (state == BrokerDataFetchState.loading)
            const Text(
              'Loading broker connectors...',
              style: TextStyle(color: Colors.white70, fontSize: 12),
            )
          else if (state == BrokerDataFetchState.empty)
            const Text(
              'No broker connectors returned by backend.',
              style: TextStyle(color: Colors.white70, fontSize: 12),
            )
          else if (state == BrokerDataFetchState.error ||
              state == BrokerDataFetchState.authRequired ||
              state == BrokerDataFetchState.unavailable)
            Text(
              _orchestrator.brokersError ??
                  'Broker connector list unavailable.',
              style: const TextStyle(color: Colors.orangeAccent, fontSize: 12),
            )
          else
            ...brokers.map((b) {
              return ListTile(
                dense: true,
                contentPadding: EdgeInsets.zero,
                title: Text(
                  b.name,
                  style: TextStyle(
                    color: b.isActive ? Colors.white : Colors.white60,
                    fontWeight: FontWeight.bold,
                    fontSize: 13,
                  ),
                ),
                subtitle: Text(
                  '${b.apiHealth} • ${b.tokenExpiry}',
                  style: TextStyle(
                    color: b.isActive ? Colors.greenAccent : Colors.grey,
                    fontSize: 10,
                  ),
                ),
                trailing: b.isActive
                    ? const Icon(
                        Icons.check_circle,
                        color: Colors.greenAccent,
                        size: 18,
                      )
                    : ElevatedButton(
                        onPressed: null,
                        style: ElevatedButton.styleFrom(
                          padding: const EdgeInsets.symmetric(horizontal: 8),
                          visualDensity: VisualDensity.compact,
                        ),
                        child: const Text(
                          'Connect',
                          style: TextStyle(fontSize: 10),
                        ),
                      ),
              );
            }),
        ],
      ),
    );
  }

  Widget _buildAuditLogsCard() {
    final logs = _orchestrator.getAuditLogs();
    final state = _orchestrator.auditLogsState;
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
            'Module 7 — Broker Action Audit Logs',
            style: TextStyle(
              fontWeight: FontWeight.bold,
              fontSize: 14,
              color: Colors.white,
            ),
          ),
          const SizedBox(height: 10),
          if (state == BrokerDataFetchState.loading)
            const Text(
              'Loading audit logs...',
              style: TextStyle(color: Colors.white70, fontSize: 12),
            )
          else if (state == BrokerDataFetchState.authRequired ||
              state == BrokerDataFetchState.error ||
              state == BrokerDataFetchState.unavailable)
            Text(
              _orchestrator.auditLogsError ?? 'Audit logs unavailable.',
              style: const TextStyle(color: Colors.orangeAccent, fontSize: 12),
            )
          else if (logs.isEmpty)
            const Text(
              'No broker audit events recorded.',
              style: TextStyle(color: Colors.white70, fontSize: 12),
            )
          else
            ...logs.take(5).map((l) {
              final detail = l.details.isNotEmpty ? l.details : l.status;
              return Padding(
                padding: const EdgeInsets.only(bottom: 6.0),
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text(
                      '[${l.action}] ${l.brokerName}',
                      style: const TextStyle(
                        color: Colors.cyanAccent,
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    Flexible(
                      child: Text(
                        detail,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: Colors.grey,
                          fontSize: 10,
                        ),
                      ),
                    ),
                  ],
                ),
              );
            }),
        ],
      ),
    );
  }
}
