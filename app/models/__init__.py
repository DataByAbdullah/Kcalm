"""SQLAlchemy models and reusable model utilities."""
from app.models.weight_log import WeightLog
from app.models.step_log import StepLog
from app.models.daily_metrics import DailyMetrics
from app.models.rate_limit import RateLimitBucket
from app.models.password_reset_job import PasswordResetJob
from app.models.habit import Habit, HabitCompletion
from app.models.notification import Notification

from app.models.extra_food_log import (
    ExtraFoodLog,
    ExtraFoodLogNutrientSnapshot,
)
from app.models.base import TimestampMixin, TimestampedUUIDBase, UUIDPrimaryKeyMixin
from app.models.adaptation import MealPlanAdaptationSnapshot
from app.models.food import Food, FoodNutrient, FoodServing
from app.models.grocery import GroceryList, GroceryListItem
from app.models.kitchen import KitchenGroceryTransfer, KitchenItem
from app.models.meal_log import MealLog, MealLogNutrientSnapshot
from app.models.meal_plan import (
    MealPlan,
    MealPlanItemIngredientSnapshot,
    MealPlanItem,
    MealPlanItemNutrientSnapshot,
    MealPlanMicronutrientTargetSnapshot,
    WeeklyMealPlan,
)
from app.models.recipe import (
    Recipe,
    RecipeEquipment,
    RecipeIngredient,
    RecipeNutrient,
    RecipeStep,
    RecipeTag,
    RecipeTagLink,
)
from app.models.recipe_execution import (
    RecipeExecutionSession,
    RecipeExecutionStepSnapshot,
)
from app.models.user import User
from app.models.user_profile import (
    UserAllergy,
    UserDietaryRestriction,
    UserDislikedFood,
    UserEquipment,
    UserPreferredFood,
    UserProfile,
)

__all__ = [
    "WeightLog",
    "StepLog",
    "DailyMetrics",
    "RateLimitBucket",
    "PasswordResetJob",
    "Habit",
    "HabitCompletion",
    "Notification",
    "ExtraFoodLogNutrientSnapshot",
    "ExtraFoodLog",
    "TimestampMixin",
    "TimestampedUUIDBase",
    "UUIDPrimaryKeyMixin",
    "MealPlanAdaptationSnapshot",
    "Food",
    "FoodNutrient",
    "FoodServing",
    "GroceryList",
    "GroceryListItem",
    "KitchenItem",
    "KitchenGroceryTransfer",
    "MealLog",
    "MealLogNutrientSnapshot",
    "MealPlan",
    "MealPlanItem",
    "MealPlanItemIngredientSnapshot",
    "MealPlanItemNutrientSnapshot",
    "MealPlanMicronutrientTargetSnapshot",
    "WeeklyMealPlan",
    "Recipe",
    "RecipeEquipment",
    "RecipeIngredient",
    "RecipeNutrient",
    "RecipeStep",
    "RecipeTag",
    "RecipeTagLink",
    "RecipeExecutionSession",
    "RecipeExecutionStepSnapshot",
    "User",
    "UserAllergy",
    "UserDietaryRestriction",
    "UserDislikedFood",
    "UserEquipment",
    "UserPreferredFood",
    "UserProfile",
]
