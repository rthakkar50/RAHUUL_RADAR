import 'package:flutter/material.dart';
import '../../../core/network/api_config.dart';
import '../../../core/network/network_manager.dart';
import '../../../core/theme/theme_controller.dart';
import '../forensics/ai_forensics_screen.dart';
import '../profile/user_profile_screen.dart';
import '../quant_lab/quant_lab_screen.dart';
import '../risk/ai_risk_command_center_screen.dart';
import '../risk/risk_screen.dart';
import 'broker_settings_screen.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  final TextEditingController _ipController = TextEditingController(
    text: NetworkManager.instance.userSavedUrl,
  );
  final TextEditingController _portController = TextEditingController(
    text: '8000',
  );

  bool _isTesting = false;

  @override
  void dispose() {
    _ipController.dispose();
    _portController.dispose();
    super.dispose();
  }

  Future<void> _saveApiSettings() async {
    setState(() => _isTesting = true);
    await ApiConfig.saveSettings(
      _ipController.text,
      _portController.text,
      'Production',
    );
    if (!mounted) return;
    setState(() => _isTesting = false);

    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          'Saved: ${NetworkManager.instance.serverType} (${NetworkManager.instance.latencyMs}ms)',
        ),
        backgroundColor: NetworkManager.instance.state == NetworkState.offline
            ? Theme.of(context).colorScheme.error
            : const Color(0xFF10B981),
      ),
    );
  }

  Future<void> _runManualTest() async {
    setState(() => _isTesting = true);
    final details = await NetworkManager.instance.runFullDiagnostics();
    if (!mounted) return;
    setState(() => _isTesting = false);

    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final diag = (details['diagnostics'] as Map<String, dynamic>?) ?? {};

    showModalBottomSheet(
      context: context,
      backgroundColor: colors.surface,
      isScrollControlled: true,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(16)),
      ),
      builder: (ctx) {
        return SafeArea(
          top: false,
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text(
                      'Server Diagnostics',
                      style: TextStyle(
                        color: colors.onSurface,
                        fontSize: 16,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    IconButton(
                      icon: Icon(
                        Icons.close,
                        color: colors.onSurface.withValues(alpha: 0.6),
                      ),
                      onPressed: () => Navigator.pop(ctx),
                    ),
                  ],
                ),
                const Divider(),
                const SizedBox(height: 8),
                _diagRow(ctx, 'Server URL', '${details['currentUrl'] ?? 'N/A'}'),
                _diagRow(ctx, 'Server Type', '${details['serverType'] ?? 'N/A'}'),
                _diagRow(ctx, 'Latency', '${details['latencyMs']} ms'),
                _diagRow(ctx, 'HTTP Status', '${details['httpStatus']}'),
                _diagRow(ctx, 'Market Status', '${details['marketStatus'] ?? 'N/A'}'),
                if (details['failureReason'] != null)
                  _diagRow(ctx, 'Issue', '${details['failureReason']}'),
                if (diag.isNotEmpty) ...[
                  const SizedBox(height: 12),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: diag.entries.map((e) {
                      final isPass = e.value.toString().contains('PASS') ||
                          e.value.toString().contains('200');
                      final c = isPass
                          ? const Color(0xFF10B981)
                          : colors.error;
                      return Chip(
                        backgroundColor: c.withValues(alpha: 0.12),
                        side: BorderSide(color: c.withValues(alpha: 0.5)),
                        label: Text(
                          '${e.key}: ${e.value}',
                          style: TextStyle(color: c, fontSize: 11),
                        ),
                      );
                    }).toList(),
                  ),
                ],
              ],
            ),
          ),
        );
      },
    );
  }

  Widget _diagRow(BuildContext context, String label, String val) {
    final colors = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(
            label,
            style: TextStyle(
              color: colors.onSurface.withValues(alpha: 0.6),
              fontSize: 12,
            ),
          ),
          const SizedBox(width: 12),
          Flexible(
            child: Text(
              val,
              textAlign: TextAlign.right,
              style: TextStyle(
                color: colors.onSurface,
                fontSize: 12,
                fontWeight: FontWeight.w500,
              ),
            ),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final state = NetworkManager.instance.state;

    final bool isOnline = state != NetworkState.offline &&
        state != NetworkState.error &&
        state != NetworkState.checking &&
        state != NetworkState.discovering &&
        state != NetworkState.connecting;
    final Color statusColor = isOnline
        ? const Color(0xFF10B981)
        : (state == NetworkState.offline || state == NetworkState.error)
            ? colors.error
            : const Color(0xFFF59E0B);
    final String statusText = isOnline
        ? 'Connected (${NetworkManager.instance.latencyMs} ms)'
        : (state == NetworkState.offline || state == NetworkState.error)
            ? 'Offline'
            : 'Connecting...';

    return Scaffold(
      appBar: AppBar(
        title: const Text(
          'Settings',
          style: TextStyle(fontWeight: FontWeight.w600, fontSize: 18),
        ),
      ),
      body: ListenableBuilder(
        listenable: ThemeController.instance,
        builder: (context, _) {
          final isDark = ThemeController.instance.isDark;
          return ListView(
            padding: const EdgeInsets.all(16),
            children: [
              _sectionTitle(context, 'APPEARANCE'),
              _buildCard(context, [
                SwitchListTile(
                  secondary: Icon(
                    isDark ? Icons.dark_mode_outlined : Icons.light_mode_outlined,
                    color: colors.primary,
                  ),
                  title: const Text(
                    'Dark Mode',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    isDark ? 'Sober dark theme active' : 'Clean light theme active',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  value: isDark,
                  onChanged: (_) => ThemeController.instance.toggleTheme(),
                ),
              ]),
              const SizedBox(height: 16),

              _sectionTitle(context, 'BROKER & ACCOUNT'),
              _buildCard(context, [
                ListTile(
                  leading: Icon(
                    Icons.account_balance_wallet_outlined,
                    color: colors.primary,
                  ),
                  title: const Text(
                    'Broker Connection',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Paytm Money OAuth & Funds',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const BrokerSettingsScreen(),
                    ),
                  ),
                ),
                const Divider(height: 1),
                ListTile(
                  leading: Icon(
                    Icons.person_outline,
                    color: colors.primary,
                  ),
                  title: const Text(
                    'Profile & Session',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Account info & sign out',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const UserProfileScreen(),
                    ),
                  ),
                ),
                const Divider(height: 1),
                ListTile(
                  leading: Icon(
                    Icons.shield_outlined,
                    color: colors.primary,
                  ),
                  title: const Text(
                    'Risk Management',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Kill switch, auto-trading & exposure',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const RiskScreen(),
                    ),
                  ),
                ),
                Divider(height: 1, color: colors.outline.withValues(alpha: 0.25)),
                ListTile(
                  leading: Icon(Icons.security_outlined, color: colors.primary),
                  title: const Text(
                    'AI Risk Command Center',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Portfolio heatmap, sector exposure & stress matrix',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const AiRiskCommandCenterScreen(),
                    ),
                  ),
                ),
                const Divider(height: 1),
                ListTile(
                  leading: const Icon(
                    Icons.science_outlined,
                    color: Colors.cyanAccent,
                  ),
                  title: const Text(
                    'Quant Lab',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Paper trade backtest metrics & direction breakdown',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const QuantLabScreen(),
                    ),
                  ),
                ),
                const Divider(height: 1),
                ListTile(
                  leading: const Icon(
                    Icons.biotech_outlined,
                    color: Colors.amberAccent,
                  ),
                  title: const Text(
                    'AI Forensics',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Closed paper trade root-cause & R-multiple audit',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const AiForensicsScreen(),
                    ),
                  ),
                ),
              ]),
              const SizedBox(height: 16),

              _sectionTitle(context, 'SERVER'),
              _buildCard(context, [
                ListTile(
                  leading: Icon(Icons.dns_outlined, color: statusColor),
                  title: Text(
                    statusText,
                    style: TextStyle(
                      color: statusColor,
                      fontSize: 14,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  subtitle: Text(
                    NetworkManager.instance.baseUrl,
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                  ),
                  trailing: _isTesting
                      ? const SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : IconButton(
                          icon: Icon(Icons.refresh, color: colors.primary),
                          onPressed: () async {
                            setState(() => _isTesting = true);
                            await NetworkManager.instance
                                .startPlatformAwareDiscovery();
                            if (mounted) setState(() => _isTesting = false);
                          },
                        ),
                ),
                if (!NetworkManager.instance.isProduction()) ...[
                  const Divider(height: 1),
                  Padding(
                    padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        TextField(
                          controller: _ipController,
                          style: const TextStyle(fontSize: 13),
                          decoration: const InputDecoration(
                            labelText: 'Custom Server URL',
                            border: OutlineInputBorder(),
                            isDense: true,
                          ),
                        ),
                        const SizedBox(height: 8),
                        FilledButton(
                          onPressed: _saveApiSettings,
                          child: const Text('Save'),
                        ),
                      ],
                    ),
                  ),
                ],
                const Divider(height: 1),
                ListTile(
                  leading: Icon(Icons.speed_outlined, color: colors.primary),
                  title: const Text(
                    'Run Connection Test',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  trailing: Icon(
                    Icons.chevron_right,
                    color: colors.onSurface.withValues(alpha: 0.5),
                  ),
                  onTap: _isTesting ? null : _runManualTest,
                ),
              ]),
              const SizedBox(height: 16),

              _sectionTitle(context, 'ABOUT'),
              _buildCard(context, [
                ListTile(
                  leading: Icon(Icons.info_outline, color: colors.primary),
                  title: const Text(
                    'Rahuul Radar',
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w500),
                  ),
                  subtitle: Text(
                    'Version 6.6.0',
                    style: TextStyle(
                      fontSize: 12,
                      color: colors.onSurface.withValues(alpha: 0.6),
                    ),
                  ),
                ),
              ]),
            ],
          );
        },
      ),
    );
  }

  Widget _sectionTitle(BuildContext context, String title) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8, left: 4),
      child: Text(
        title,
        style: TextStyle(
          color: Theme.of(context).colorScheme.onSurface.withValues(alpha: 0.55),
          fontWeight: FontWeight.w600,
          fontSize: 11,
          letterSpacing: 0.8,
        ),
      ),
    );
  }

  Widget _buildCard(BuildContext context, List<Widget> children) {
    final theme = Theme.of(context);
    return Material(
      color: theme.colorScheme.surface,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(color: theme.dividerColor),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(children: children),
    );
  }
}
