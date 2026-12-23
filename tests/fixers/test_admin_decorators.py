from __future__ import annotations

from functools import partial

from django_upgrade.data import Settings
from tests.fixers import tools

settings = Settings(target_version=(3, 2))
check_noop = partial(tools.check_noop, settings=settings)
check_transformed = partial(tools.check_transformed, settings=settings)


class TestActionFunctions:
    def test_module_unknown_attribute(self):
        check_noop(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.long_description = "yada"
            """,
        )

    def test_module_incorrect_argument_count(self):
        check_noop(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request):
                ...

            make_published.short_description = "yada"
            """,
        )

    def test_module_kwargs(self):
        check_noop(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset, *, extra=True):
                ...

            make_published.short_description = "yada"
            """,
        )

    def test_module_admin_not_imported(self):
        check_noop(
            """\
            def make_published(modeladmin, request, queryset):
                ...

            make_published.short_description = 'yada'
            """,
        )

    def test_module_admin_imported_with_as(self):
        check_noop(
            """\
            from django.contrib import admin as shmadmin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.long_description = "yada"
            """,
        )

    def test_module_admin_using_setattr(self):
        check_noop(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            setattr(make_published, "long_description", "yada")
            """,
        )

    def test_module_description(self):
        check_transformed(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            @admin.action(
                description='yada'
            )
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_module_pos_only_args(self):
        check_transformed(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset, /):
                ...

            make_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            @admin.action(
                description='yada'
            )
            def make_published(modeladmin, request, queryset, /):
                ...

            """,
        )

    def test_module_permissions(self):
        check_transformed(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.allowed_permissions = ('change',)
            """,
            """\
            from django.contrib import admin

            @admin.action(
                permissions=('change',)
            )
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_module_both(self):
        check_transformed(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.allowed_permissions = ('change',)
            make_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            @admin.action(
                description='yada',
                permissions=('change',),
            )
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_module_both_existing_decorator(self):
        check_transformed(
            """\
            from django.contrib import admin

            @some_decorator
            def make_published(modeladmin, request, queryset):
                ...

            make_published.allowed_permissions = ('change',)
            make_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            @admin.action(
                description='yada',
                permissions=('change',),
            )
            @some_decorator
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_module_description_multiline(self):
        # We don't really care about parenthesizing this nicely, just that it's
        # valid syntax
        check_transformed(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.short_description = (
                'yada'
                'yada!'
            )
            """,
            """\
            from django.contrib import admin

            @admin.action(
                description='yada'
                    'yada!'
            )
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_module_comment_not_copied(self):
        # Mypy complains about setting the func attribute, but not about the
        # decorator, so it seems wise to ensure comments aren't copied.
        check_transformed(
            """\
            from django.contrib import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.short_description = 'yada'  # type: ignore [attr-defined]
            """,
            """\
            from django.contrib import admin

            @admin.action(
                description='yada'
            )
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_module_gis(self):
        check_transformed(
            """\
            from django.contrib.gis import admin

            def make_published(modeladmin, request, queryset):
                ...

            make_published.short_description = 'yada'
            """,
            """\
            from django.contrib.gis import admin

            @admin.action(
                description='yada'
            )
            def make_published(modeladmin, request, queryset):
                ...

            """,
        )

    def test_class_unknown_attribute(self):
        check_noop(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                def make_published(modeladmin, request, queryset):
                    ...

                make_published.long_description = "yada"
            """,
        )

    def test_class_description(self):
        check_transformed(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                def make_published(self, request, queryset):
                    ...

                make_published.short_description = "yada"
            """,
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                @admin.action(
                    description="yada"
                )
                def make_published(self, request, queryset):
                    ...

            """,
        )

    def test_class_permissions(self):
        check_transformed(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                def make_published(self, request, queryset):
                    ...

                make_published.allowed_permissions = ('change',)
            """,
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                @admin.action(
                    permissions=('change',)
                )
                def make_published(self, request, queryset):
                    ...

            """,
        )

    def test_class_both(self):
        check_transformed(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                def make_published(self, request, queryset):
                    ...

                make_published.allowed_permissions = ('change',)
                make_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                @admin.action(
                    description='yada',
                    permissions=('change',),
                )
                def make_published(self, request, queryset):
                    ...

            """,
        )

    def test_class_both_existing_decorator(self):
        check_transformed(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                @some_decorator
                def make_published(self, request, queryset):
                    ...

                make_published.allowed_permissions = ('change',)
                make_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                @admin.action(
                    description='yada',
                    permissions=('change',),
                )
                @some_decorator
                def make_published(self, request, queryset):
                    ...

            """,
        )

    def test_class_gis(self):
        check_transformed(
            """\
            from django.contrib.gis import admin

            class BookAdmin(admin.ModelAdmin):
                def make_published(self, request, queryset):
                    ...

                make_published.short_description = 'yada'
            """,
            """\
            from django.contrib.gis import admin

            class BookAdmin(admin.ModelAdmin):
                @admin.action(
                    description='yada'
                )
                def make_published(self, request, queryset):
                    ...

            """,
        )


class TestDisplayFunctions:
    def test_module_value_defined_after_function(self):
        # DESCRIPTION cannot be hoisted above the function
        check_noop(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            DESCRIPTION = "Name"

            upper_case_name.short_description = DESCRIPTION
            """,
        )

    def test_class_value_defined_after_function(self):
        check_noop(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                DESCRIPTION = "Is Published?"

                is_published.short_description = DESCRIPTION
            """,
        )

    def test_module_value_defined_before_function(self):
        check_transformed(
            """\
            from django.contrib import admin

            DESCRIPTION = "Name"

            def upper_case_name(obj):
                ...

            upper_case_name.short_description = DESCRIPTION
            """,
            """\
            from django.contrib import admin

            DESCRIPTION = "Name"

            @admin.display(
                description=DESCRIPTION
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_unknown_attribute(self):
        check_noop(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            upper_case_name.long_description = "yada"
            """,
        )

    def test_module_incorrect_argument_count(self):
        check_noop(
            """\
            from django.contrib import admin

            def upper_case_name(obj, obj2):
                ...

            upper_case_name.short_description = "yada"
            """,
        )

    def test_module_kwargs(self):
        check_noop(
            """\
            from django.contrib import admin

            def upper_case_name(obj, *, proper=True):
                ...

            upper_case_name.short_description = "yada"
            """,
        )

    def test_module_admin_not_imported(self):
        check_noop(
            """\
            def upper_case_name(obj):
                ...

            upper_case_name.short_description = 'yada'
            """,
        )

    def test_module_admin_imported_with_as(self):
        check_noop(
            """\
            from django.contrib import admin as shmadmin

            def upper_case_name(obj):
                ...

            upper_case_name.short_description = "yada"
            """,
        )

    def test_module_admin_using_setattr(self):
        check_noop(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            setattr(upper_case_name, "short_description", "yada")
            """,
        )

    def test_module_description(self):
        check_transformed(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            upper_case_name.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            @admin.display(
                description='yada'
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_boolean(self):
        check_transformed(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            upper_case_name.boolean = True
            """,
            """\
            from django.contrib import admin

            @admin.display(
                boolean=True
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_empty_value(self):
        check_transformed(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            upper_case_name.empty_value_display = "xxx"
            """,
            """\
            from django.contrib import admin

            @admin.display(
                empty_value="xxx"
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_ordering(self):
        check_transformed(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            upper_case_name.admin_order_field = "name"
            """,
            """\
            from django.contrib import admin

            @admin.display(
                ordering="name"
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_all(self):
        # boolean and empty_value are mutually exclusive but we don't check
        # that here, let it crash at runtime
        check_transformed(
            """\
            from django.contrib import admin

            def upper_case_name(obj):
                ...

            upper_case_name.empty_value_display = "xxx"
            upper_case_name.short_description = 'yada'
            upper_case_name.admin_order_field = "name"
            upper_case_name.boolean = True
            """,
            """\
            from django.contrib import admin

            @admin.display(
                description='yada',
                boolean=True,
                empty_value="xxx",
                ordering="name",
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_all_existing_decorator(self):
        # boolean and empty_value are mutually exclusive but we don't check
        # that here, let it crash at runtime
        check_transformed(
            """\
            from django.contrib import admin

            @some_decorator
            def upper_case_name(obj):
                ...

            upper_case_name.empty_value_display = "xxx"
            upper_case_name.short_description = 'yada'
            upper_case_name.admin_order_field = "name"
            upper_case_name.boolean = True
            """,
            """\
            from django.contrib import admin

            @admin.display(
                description='yada',
                boolean=True,
                empty_value="xxx",
                ordering="name",
            )
            @some_decorator
            def upper_case_name(obj):
                ...

            """,
        )

    def test_module_gis(self):
        check_transformed(
            """\
            from django.contrib.gis import admin

            def upper_case_name(obj):
                ...

            upper_case_name.short_description = 'yada'
            """,
            """\
            from django.contrib.gis import admin

            @admin.display(
                description='yada'
            )
            def upper_case_name(obj):
                ...

            """,
        )

    def test_class_unknown_attribute(self):
        check_noop(
            """\
            from django.contrib import admin

            class BookAdmin(admin.ModelAdmin):
                def is_published(self. obj):
                    ...

                is_published.long_description = "yada"
            """,
        )

    def test_class_description(self):
        check_transformed(
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                is_published.short_description = 'yada'
            """,
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    description='yada'
                )
                def is_published(self, obj):
                    ...

            """,
        )

    def test_class_boolean(self):
        check_transformed(
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                is_published.boolean = True
            """,
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    boolean=True
                )
                def is_published(self, obj):
                    ...

            """,
        )

    def test_class_empty_value(self):
        check_transformed(
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                is_published.empty_value_display = "xxx"
            """,
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    empty_value="xxx"
                )
                def is_published(self, obj):
                    ...

            """,
        )

    def test_class_ordering(self):
        check_transformed(
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                is_published.admin_order_field = "-publish_date"
            """,
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    ordering="-publish_date"
                )
                def is_published(self, obj):
                    ...

            """,
        )

    def test_class_many(self):
        check_transformed(
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                is_published.boolean = True
                is_published.admin_order_field = '-publish_date'
                is_published.short_description = 'Is Published?'
            """,
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    description='Is Published?',
                    boolean=True,
                    ordering='-publish_date',
                )
                def is_published(self, obj):
                    ...

            """,
        )

    def test_class_many_existing_decorator(self):
        check_transformed(
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @some_decorator
                def is_published(self, obj):
                    ...

                is_published.boolean = True
                is_published.admin_order_field = '-publish_date'
                is_published.short_description = 'Is Published?'
            """,
            """\
            from django.contrib import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    description='Is Published?',
                    boolean=True,
                    ordering='-publish_date',
                )
                @some_decorator
                def is_published(self, obj):
                    ...

            """,
        )

    def test_class_gis(self):
        check_transformed(
            """\
            from django.contrib.gis import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                def is_published(self, obj):
                    ...

                is_published.short_description = 'Is Published?'
            """,
            """\
            from django.contrib.gis import admin

            @admin.register(Book)
            class BookAdmin(admin.ModelAdmin):
                @admin.display(
                    description='Is Published?'
                )
                def is_published(self, obj):
                    ...

            """,
        )


class TestModelDisplayFunctions:
    def test_display_method_in_model(self):
        check_transformed(
            """\
            from django.db import models

            class Book(models.Model):
                def published(self):
                    ...

                published.boolean = True
            """,
            """\
            from django.contrib import admin as django_admin
            from django.db import models

            class Book(models.Model):
                @django_admin.display(
                    boolean=True
                )
                def published(self):
                    ...

            """,
            filename="books/models.py",
        )

    def test_no_change_if_alias_is_already_bound(self):
        check_noop(
            """\
            from django.db import models

            django_admin = object()

            class Book(models.Model):
                def published(self):
                    ...

                published.boolean = True
            """,
            filename="books/models.py",
        )

    def test_no_change_if_models_is_reimported(self):
        check_noop(
            """\
            from django.db import models
            from unrelated_package import models

            class Book(models.Model):
                def published(self):
                    ...

                published.boolean = True
            """,
            filename="books/models.py",
        )

    def test_no_change_for_non_model_class(self):
        check_noop(
            """\
            from django.db import models

            class Book:
                def published(self):
                    ...

                published.boolean = True
            """,
            filename="books/models.py",
        )

    def test_repeated_runs_leave_unrelated_helper_alone(self):
        check_noop(
            """\
            from django.contrib import admin as django_admin
            from django.db import models

            def helper(obj):
                ...

            helper.short_description = "Not a display function"

            class Book(models.Model):
                @django_admin.display(boolean=True)
                def published(self):
                    ...
            """,
            filename="books/models.py",
        )

    def test_wildcard_import(self):
        check_noop(
            """\
            from django.db import models
            from .helpers import *

            class Book(models.Model):
                def published(self):
                    ...

                published.boolean = True
            """,
            filename="books/models.py",
        )

    def test_rebound_models_is_not_a_django_model(self):
        check_noop(
            """\
            from django.db import models

            models = get_other_models()

            class Book(models.Model):
                def published(self):
                    ...

                published.boolean = True
            """,
            filename="books/models.py",
        )
