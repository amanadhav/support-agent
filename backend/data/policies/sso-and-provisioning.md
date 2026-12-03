---
title: SSO, SCIM, and audit logs
doc_id: sso-and-provisioning
tier: enterprise
updated: 2026-11-11
tags: [sso, saml, scim, audit-logs, enterprise, identity]
---

# SSO, SCIM, and audit logs

Single sign-on, automated provisioning, and audit logs are Enterprise features. This page explains what each one does and how it is set up.

## Single sign-on with SAML

With SSO/SAML, members sign in to Nimbus Cloud through the company identity provider instead of a Nimbus Cloud password. Nimbus Cloud works with any identity provider that supports SAML 2.0.

An organization admin configures SSO from Settings > Security > Single sign-on by entering the identity provider's sign-in URL and signing certificate, then testing the connection. Once SSO is required for the organization, password sign-in is turned off for its members and password reset emails are no longer sent to them: passwords are managed in the identity provider.

At least one organization admin keeps a break-glass sign-in so the organization is not locked out if the identity provider is unavailable.

## SCIM provisioning

SCIM keeps the member list in step with the company directory:

- A user added to the Nimbus Cloud application in the identity provider gets a Nimbus Cloud account automatically.
- A user removed or deactivated in the directory loses access to Nimbus Cloud. Their files stay in the workspace and are reassigned to an admin.
- Group membership in the directory can map to teams in Nimbus Cloud.

SCIM is turned on from Settings > Security > Provisioning, which generates the SCIM endpoint and token to enter in the identity provider. Because Enterprise seats are unlimited, provisioning a user never fails for lack of a seat.

## Two-factor authentication with SSO

Two-factor authentication is enforced for every Enterprise organization. When SSO is required, the second factor is checked by the identity provider at sign-in. Members who still sign in with a Nimbus Cloud password, such as the break-glass admin, must use Nimbus Cloud 2FA.

## Audit logs

Audit logs record security-relevant events in the organization: sign-ins and failed sign-ins, changes to members and permissions, sharing links created or revoked, API key creation and rotation, and changes to security settings. Each entry shows who did what, when, and from which IP address.

Organization admins view and filter audit logs under Settings > Security > Audit logs and can export them as CSV or stream them to a security monitoring tool. Audit logs are read-only: entries cannot be edited or deleted by anyone in the organization.

## Getting help with setup

The account's customer success manager coordinates SSO and SCIM setup during onboarding and can bring in a solutions engineer. Nimbus Assist can explain these features, but it does not change an organization's SSO or SCIM configuration, and it does not troubleshoot the identity provider itself.

## Availability on other plans

SSO/SAML, SCIM, and audit logs are not available on Free or Pro. A team that needs them moves to Enterprise through the sales team.
