import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/core/theme/app_design_system.dart';
import 'package:mobile/data/models/dashboard_data_model.dart';
import 'package:mobile/data/repositories/dashboard_repository.dart';
import 'package:mobile/presentation/screens/dashboard/dashboard_screen.dart';

DashboardDataModel _makeDashboardData({
  required String provider,
  String providerHealth = 'HEALTHY',
  bool fallbackUsed = false,
  bool paytmAuthenticated = false,
  bool isStale = false,
  String marketStatus = 'OPEN',
  String marketQuality = 'HIGH',
}) {
  return DashboardDataModel(
    serverStatus: 'ONLINE',
    marketStatus: marketStatus,
    brokerStatusLabel: DashboardRepository.buildProviderStatusLabel(
      provider: provider,
      providerHealth: providerHealth,
      fallbackUsed: fallbackUsed,
      paytmAuthenticated: paytmAuthenticated,
    ),
    actualBrokerFundsLabel: 'UNAVAILABLE',
    virtualRiskCapitalLabel: '₹10,00,000',
    totalScanned: 200,
    qualifiedSignals: 1,
    marketQuality: marketQuality,
    lastScanTime: '2026-12-10 14:00:00 IST',
    cacheAgeDisplay: '10s',
    isStale: isStale,
    provider: provider,
    providerHealth: providerHealth,
    fallbackUsed: fallbackUsed,
    paytmAuthenticated: paytmAuthenticated,
    qualifiedResults: const [],
    topPick: null,
    isOnline: true,
  );
}

void main() {
  group('MOBILE-SCANNER-STAGE-03A Dashboard Provider-Specific Status', () {
    test(
      '1. ANGEL + paytmAuthenticated=false never shows Paytm Unauthenticated or Yahoo Fallback',
      () {
        final label = DashboardRepository.buildProviderStatusLabel(
          provider: 'ANGEL',
          providerHealth: 'HEALTHY',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(label, equals('Provider: Angel One (HEALTHY)'));
        expect(label, isNot(contains('Paytm')));
        expect(label, isNot(contains('Yahoo')));

        final d = _makeDashboardData(
          provider: 'ANGEL',
          providerHealth: 'HEALTHY',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(DashboardScreen.resolveVerdictLabel(d), equals('QUALITY: HIGH'));
        expect(
          DashboardScreen.resolveVerdictColor(d),
          equals(AppDesignSystem.success),
        );
      },
    );

    test(
      '2. DHAN + paytmAuthenticated=false never shows Paytm Unauthenticated or Yahoo Fallback',
      () {
        final label = DashboardRepository.buildProviderStatusLabel(
          provider: 'DHAN',
          providerHealth: 'HEALTHY',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(label, equals('Provider: Dhan (HEALTHY)'));
        expect(label, isNot(contains('Paytm')));
        expect(label, isNot(contains('Yahoo')));

        final d = _makeDashboardData(
          provider: 'DHAN',
          providerHealth: 'HEALTHY',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(DashboardScreen.resolveVerdictLabel(d), equals('QUALITY: HIGH'));
        expect(
          DashboardScreen.resolveVerdictColor(d),
          equals(AppDesignSystem.success),
        );
      },
    );

    test(
      '3. PAYTM + paytmAuthenticated=false shows Paytm Unauthenticated without claiming Yahoo',
      () {
        final label = DashboardRepository.buildProviderStatusLabel(
          provider: 'PAYTM',
          providerHealth: 'DEGRADED',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(label, equals('Broker: Paytm Unauthenticated'));
        expect(label, isNot(contains('Yahoo')));

        final d = _makeDashboardData(
          provider: 'PAYTM',
          providerHealth: 'DEGRADED',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(
          DashboardScreen.resolveVerdictLabel(d),
          equals('PAYTM UNAUTHENTICATED'),
        );
        expect(
          DashboardScreen.resolveVerdictColor(d),
          equals(Colors.amberAccent),
        );
      },
    );

    test(
      '4. YAHOO with fallbackUsed=true identifies Yahoo fallback accurately',
      () {
        final label = DashboardRepository.buildProviderStatusLabel(
          provider: 'YAHOO',
          providerHealth: 'DEGRADED',
          fallbackUsed: true,
          paytmAuthenticated: false,
        );
        expect(label, equals('Provider: Yahoo Finance (Fallback Active)'));

        final d = _makeDashboardData(
          provider: 'YAHOO',
          providerHealth: 'DEGRADED',
          fallbackUsed: true,
          paytmAuthenticated: false,
        );
        expect(
          DashboardScreen.resolveVerdictLabel(d),
          equals('YAHOO FALLBACK ONLY'),
        );
        expect(
          DashboardScreen.resolveVerdictColor(d),
          equals(Colors.amberAccent),
        );
      },
    );

    test(
      '5. UNKNOWN provider shows neutral unknown status without inventing auth/fallback',
      () {
        final label = DashboardRepository.buildProviderStatusLabel(
          provider: 'UNKNOWN',
          providerHealth: 'UNKNOWN',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(label, equals('Provider: Unknown'));
        expect(label, isNot(contains('Paytm')));
        expect(label, isNot(contains('Yahoo')));

        final d = _makeDashboardData(
          provider: 'UNKNOWN',
          providerHealth: 'UNKNOWN',
          fallbackUsed: false,
          paytmAuthenticated: false,
        );
        expect(
          DashboardScreen.resolveVerdictLabel(d),
          equals('PROVIDER UNKNOWN'),
        );
        expect(
          DashboardScreen.resolveVerdictColor(d),
          equals(Colors.amberAccent),
        );
      },
    );

    test(
      '6-7. Genuine fallback metadata reflects actual provider independently of paytmAuthenticated',
      () {
        final angelFallback = DashboardRepository.buildProviderStatusLabel(
          provider: 'ANGEL',
          providerHealth: 'DEGRADED',
          fallbackUsed: true,
          paytmAuthenticated: false,
        );
        expect(angelFallback, equals('Provider: Angel One (Fallback Active)'));

        final unknownFallback = _makeDashboardData(
          provider: 'UNKNOWN',
          providerHealth: 'UNKNOWN',
          fallbackUsed: true,
          paytmAuthenticated: true,
        );
        expect(
          DashboardScreen.resolveVerdictLabel(unknownFallback),
          equals('FALLBACK FEED ONLY'),
        );
        expect(
          DashboardScreen.resolveVerdictColor(unknownFallback),
          equals(Colors.amberAccent),
        );
      },
    );
  });
}
