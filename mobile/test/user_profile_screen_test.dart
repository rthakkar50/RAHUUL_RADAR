import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/auth/trading_auth_manager.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/repositories/cloud_workspace_repository.dart';
import 'package:mobile/presentation/screens/profile/user_profile_screen.dart';

class _FakeAuthManager extends TradingAuthManager {
  final bool keyPresent;

  _FakeAuthManager({this.keyPresent = true});

  @override
  Future<bool> hasTradingKey() async => keyPresent;
}

class _FakeWorkspaceRepo extends CloudWorkspaceRepository {
  final Future<UserProfileModel?> Function()? onUser;
  final Future<List<CloudBackupRecordModel>> Function()? onBackups;
  final Future<List<String>> Function()? onDevices;

  const _FakeWorkspaceRepo({this.onUser, this.onBackups, this.onDevices});

  @override
  Future<UserProfileModel?> fetchCurrentUser() async =>
      onUser != null ? onUser!() : null;

  @override
  Future<List<CloudBackupRecordModel>> fetchBackupHistory() async =>
      onBackups != null ? onBackups!() : const [];

  @override
  Future<List<String>> fetchActiveDevices() async =>
      onDevices != null ? onDevices!() : const [];
}

void main() {
  group('STAGE-09B-3 UserProfileScreen Real Data Validation', () {
    testWidgets('2, 4, 5, 6, 7, 9. Default empty repository shows no hardcoded demo data and disables unsupported backup/device actions', (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: UserProfileScreen(
            authManager: _FakeAuthManager(keyPresent: false),
            repository: const CloudWorkspaceRepository(),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // No hardcoded demo user/plan
      expect(find.textContaining('Rahuul Thakkar'), findsNothing);
      expect(find.textContaining('rahuul@thakkar.com'), findsNothing);
      expect(find.textContaining('ENTERPRISE PRO+'), findsNothing);

      expect(find.text('Profile Information Unavailable'), findsOneWidget);
      expect(find.text('Account Email: N/A'), findsOneWidget);
      expect(find.text('Trading Session: Not Configured'), findsOneWidget);

      // Devices tab
      await tester.tap(find.text('Devices'));
      await tester.pumpAndSettle();
      expect(find.text('DEVICE INFORMATION UNAVAILABLE'), findsOneWidget);
      expect(find.textContaining('iPhone 15 Pro'), findsNothing);
      expect(find.textContaining('MacBook Pro'), findsNothing);

      // Backup tab
      await tester.tap(find.text('Backup'));
      await tester.pumpAndSettle();
      expect(find.text('CLOUD BACKUP UNAVAILABLE'), findsOneWidget);
      expect(find.textContaining('2026-08-01'), findsNothing);
      final createBtn = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Create Backup'),
      );
      final restoreBtn = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Restore'),
      );
      expect(createBtn.onPressed, isNull);
      expect(restoreBtn.onPressed, isNull);

      // License tab
      await tester.tap(find.text('License'));
      await tester.pumpAndSettle();
      expect(find.text('LICENSE INFORMATION UNAVAILABLE'), findsOneWidget);
    });

    testWidgets('1 & 10. Verified profile, backup, and device records render and device revoke stays disabled', (tester) async {
      final repo = _FakeWorkspaceRepo(
        onUser: () async => const UserProfileModel(
          userId: 'ID-1',
          name: 'Verified Trader',
          email: 'trader@example.com',
          planTier: 'STANDARD',
        ),
        onDevices: () async => const ['Pixel 8 (Current)'],
        onBackups: () async => const [
          CloudBackupRecordModel(
            backupId: 'BK-99',
            timestamp: '2026-12-12 10:00',
            deviceName: 'Pixel 8',
            sizeKb: '64 KB',
          ),
        ],
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: UserProfileScreen(
            authManager: _FakeAuthManager(keyPresent: true),
            repository: repo,
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Verified Trader'), findsOneWidget);
      expect(find.text('trader@example.com'), findsOneWidget);
      expect(find.text('Trading Session: Configured on Device'), findsOneWidget);

      await tester.tap(find.text('Devices'));
      await tester.pumpAndSettle();
      expect(find.text('Pixel 8 (Current)'), findsOneWidget);
      final revokeBtn = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Revoke Unavailable'),
      );
      expect(revokeBtn.onPressed, isNull);
    });

    testWidgets('3 & 12. API error displays unavailable state with retry in Light & Dark themes', (tester) async {
      final repo = _FakeWorkspaceRepo(
        onUser: () async => throw Exception('Workspace API offline'),
      );

      for (final theme in [AppTheme.lightTheme, AppTheme.darkTheme]) {
        await tester.pumpWidget(
          MaterialApp(
            theme: theme,
            home: UserProfileScreen(
              key: ValueKey(theme.brightness),
              authManager: _FakeAuthManager(keyPresent: true),
              repository: repo,
            ),
          ),
        );
        await tester.pumpAndSettle();

        expect(find.text('Error: Workspace API offline'), findsOneWidget);
        expect(tester.takeException(), isNull);
      }
    });
  });
}
